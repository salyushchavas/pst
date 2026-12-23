"""A failed mapping request (the AI judging a request's tables) never takes its other tables with it: it is asked
again in halves, down to one table; each error is handled by what it is and logged by a fixed name (never mailbox
text); a table the AI still cannot judge is said, by file and sheet; and when every answer fails, the run stops
after a few requests instead of spending on every one.

Made-up mailboxes and a scripted AI only: no real AI, no network."""

from __future__ import annotations

import json
import sqlite3

from pstviewer import collect, workspace
from pstviewer.aitypes import AuthFailed, BadOutput, OutputTruncated, Refused, RequestTooLarge

from collect_mailbox import FakeAI, Mailbox, email_of, person, sheet, xlsx
from test_collect import FIELDS, HEADER, go, rows, spec
from test_collect_request_cap import CPT, many_kinds


def _maps(ai) -> list:
    return [r for r in ai.requests if r.schema_name == "collect_map"]


def _tables_in(req) -> int:
    return len(json.loads(req.user.split("<<<DATA\n", 1)[1].rsplit("\nDATA>>>", 1)[0])["tables"])


def _log(root, out, event: str) -> list[dict]:
    db = sqlite3.connect(str(root / "chats" / "chat0001" / "workspace.db"))
    try:
        return [json.loads(d) for (d,) in db.execute("SELECT data FROM col_log WHERE run=? AND event=? ORDER BY n",
                                                     (out.run, event))]
    finally:
        db.close()


def _names(rs) -> set[str]:
    return {r.values[FIELDS.index("Name")] for r in rs}


def _sheets_only(**kw) -> dict:
    return spec(scope={"sheets": True, "emails": False}, **kw)


def test_one_table_the_ai_cannot_judge_is_found_by_halving_and_the_others_are_judged(tmp_path):
    root, truth, aliases = many_kinds(tmp_path, kinds=12, per=2)          # one mapping request's worth
    ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, fail={'"Person 5"': -1},
                error=OutputTruncated)
    out = go(root, _sheets_only(), ai, cpt=CPT)
    sizes = [_tables_in(r) for r in _maps(ai)]
    assert sizes[0] == 12 and 1 in sizes, sizes                           # halved down to one table
    # alone it is tried twice (once with more room), and never again: not by the "more rows" look, nor the audit
    alone = [r for r in _maps(ai) if _tables_in(r) == 1 and '"Person 5"' in r.user]
    assert len(alone) == 2 and alone[1].max_output_tokens == 2 * alone[0].max_output_tokens
    found = _names(rows(root, out))
    assert found == {r[0] for k, r in enumerate(truth[:24]) if k // 2 != 5}  # every other table's people
    assert not found & {truth[10][0], truth[11][0]}
    assert out.coverage.get("stopped") is None
    uj = out.coverage["tables"]["unjudged"]
    assert uj["layouts"] == 1 and uj["by_error"] == {"cut_off": 1}
    assert uj["names"] == ["list5.xlsx / Tab5"] and uj["not_read"] == 1   # no column the fields match: not read
    assert "could not be judged by the AI" in out.result_text and "list5.xlsx / Tab5" in out.result_text
    assert "its answer was cut off" in out.result_text and "were not read" in out.result_text


def test_the_log_of_a_failed_request_holds_its_error_and_sizes_never_mailbox_text(tmp_path):
    root, truth, aliases = many_kinds(tmp_path, kinds=12, per=2)
    ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, fail={'"Person 5"': -1}, error=BadOutput)
    out = go(root, _sheets_only(), ai, cpt=CPT)
    fails = _log(root, out, "map_failed")
    assert fails and {f["error"] for f in fails} == {"bad_answer"}
    assert [f["layouts"] for f in fails][0] == 12 and fails[-1]["layouts"] == 1
    text = json.dumps(fails)
    for t in [*truth[:24]]:
        for v in t:
            assert str(v) not in text
    assert "Person" not in text and "Tab5" not in text and "list5" not in text
    assert set().union(*(f.keys() for f in fails)) == {"layouts", "error", "tries", "ids"}


def test_rows_of_a_table_still_not_judged_go_to_needs_a_look_when_its_columns_name_the_fields(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    kept = [person(300 + i) for i in range(3)]
    odd = [person(400 + i) for i in range(2)]
    mb.mail("People", "see attached", files=[("people.xlsx", "xlsx", xlsx(sheet("Joined", [
        HEADER, *[[n, email_of(n), "2024-03-04", "Northwind"] for n in kept]])))])
    mb.mail("Other", "see attached", files=[("other.xlsx", "xlsx", xlsx(sheet("Unclear", [
        ["Name", "Email", "Start date", "Company", "Remark"],
        *[[n, email_of(n), "2024-05-06", "Bluepeak", "pending"] for n in odd]])))])
    root = mb.build()
    truth = [{"Name": n, "Email": email_of(n), "Start date": "2024-03-04", "Company": "Northwind"} for n in kept]
    ai = FakeAI(truth, fail={odd[0]: -1}, error=BadOutput)
    out = go(root, _sheets_only(), ai, cpt=CPT)
    assert _names(rows(root, out)) == set(kept)
    assert out.look_result and out.look_records == 2
    ws = workspace.Workspace.open(root, "chat0001", create=False)
    try:
        assert _names(ws.iter_rows(out.look_result)) == set(odd)
    finally:
        ws.close()
    uj = out.coverage["tables"]["unjudged"]
    assert uj["layouts"] == 1 and uj["not_read"] == 0 and uj["names"] == ["other.xlsx / Unclear"]
    assert "its answer could not be read" in out.result_text and "Needs a look" in out.result_text


class _BigCutOff(FakeAI):
    """The answer is cut off whenever a request holds more than `most` tables (its answer is too long)."""

    def __init__(self, *a, most: int, **kw):
        super().__init__(*a, **kw)
        self.most = most

    def __call__(self, req):
        if req.schema_name == "collect_map" and _tables_in(req) > self.most:
            with self.lock:
                self.requests.append(req)
                self.kinds[req.schema_name] = self.kinds.get(req.schema_name, 0) + 1
            raise OutputTruncated()
        return super().__call__(req)


def test_a_request_whose_answer_is_too_long_is_halved_not_sent_again_with_more_room(tmp_path):
    root, truth, aliases = many_kinds(tmp_path, kinds=12, per=2)
    ai = _BigCutOff([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, most=6)
    out = go(root, _sheets_only(), ai, cpt=CPT)
    maps = _maps(ai)
    assert [_tables_in(r) for r in maps] == [12, 6, 6]                    # one cut off, then two halves
    assert all(r.max_output_tokens <= maps[0].max_output_tokens for r in maps)     # never more room: smaller requests
    assert _names(rows(root, out)) == {r[0] for r in truth[:24]}
    assert out.coverage["tables"]["unjudged"] == {"layouts": 0}
    assert "could not be judged" not in out.result_text


def test_a_request_too_large_or_refused_is_never_sent_again_unchanged(tmp_path):
    for err in (RequestTooLarge, Refused):
        root, truth, aliases = many_kinds(tmp_path / err.__name__, kinds=12, per=2)
        ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, fail={'"Person 5"': -1}, error=err)
        out = go(root, _sheets_only(), ai, cpt=CPT)
        users = [r.user for r in _maps(ai)]
        assert len(users) == len(set(users)), err                       # no request sent twice as it was
        kind = collect.fail_kind(err())
        assert out.coverage["tables"]["unjudged"]["by_error"] == {kind: 1}
        assert collect.FAIL_LABELS[kind] in out.result_text


def test_a_refused_key_stops_the_run_at_once(tmp_path):
    root, truth, aliases = many_kinds(tmp_path, kinds=12, per=2)
    ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, fail={"WHAT:": -1}, error=AuthFailed)
    out = go(root, _sheets_only(), ai, cpt=CPT)
    assert len(ai.requests) == 1                                          # nothing more is sent
    assert out.coverage.get("stopped") == "ai_refused"
    assert "refused this site's key" in out.result_text


def test_when_every_answer_fails_the_run_stops_after_a_few_requests(tmp_path):
    root, truth, aliases = many_kinds(tmp_path, kinds=24, per=1)          # two mapping requests' worth
    ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, fail={"Answer all": -1}, error=BadOutput)
    out = go(root, _sheets_only(), ai, cpt=CPT)
    maps = _maps(ai)
    assert out.coverage.get("stopped") == "failing"
    assert "times in a row" in out.result_text
    assert len(maps) <= 16, len(maps)                                     # bounded, whatever the tables
    assert 1 in {_tables_in(r) for r in maps}                             # it did look for one bad table
    assert all(_tables_in(r) <= 12 for r in maps)
    assert sum(_tables_in(r) for r in maps) < 24 * 3                      # far from every table asked thrice


def test_a_busy_service_is_not_asked_in_halves_but_a_timeout_is(tmp_path):
    from pstviewer.aitypes import ProviderUnavailable
    for reason, halved in (("HTTP 503", False), ("TimeoutError", True)):
        root, truth, aliases = many_kinds(tmp_path / reason.split()[0], kinds=12, per=2)

        def busy(msg="", **kw):
            e = ProviderUnavailable(msg)
            e.reason = reason
            return e
        ai = FakeAI([dict(zip(FIELDS, r)) for r in truth], aliases=aliases, fail={'"Person 5"': -1}, error=busy)
        out = go(root, _sheets_only(), ai, cpt=CPT)
        sizes = [_tables_in(r) for r in _maps(ai)]
        uj = out.coverage["tables"]["unjudged"]
        if halved:                  # a big request may take too long: smaller ones are tried
            assert 1 in sizes and uj["layouts"] == 1 and uj["by_error"] == {"timeout": 1}
        else:                       # busy: smaller requests do not help; its tables are said, the run goes on
            assert 1 not in sizes and uj["by_error"] == {"busy": 12}
            assert out.coverage.get("stopped") is None
