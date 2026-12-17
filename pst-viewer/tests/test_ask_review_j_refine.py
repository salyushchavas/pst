"""Review round J, group C (refine): a malformed REFINE draft never crashes the job (#7), and a date said about
an event ("those placed since 2024") keeps that event (#8)."""
import pytest

import fake_ai
import synth
from conftest import make_plan
from fake_ai import OracleProvider, ScriptedProvider
from pstviewer import refine, table
from pstviewer.aitypes import BadOutput
from pstviewer.askstore import AskStore
from test_ask_refine import COLS, PLACED, _copy, done_ask  # noqa: F401  (done_ask is a fixture)

# ---------------------------------------------------------------------------------------------- #7 drafts
BAD_DRAFTS = [
    {"reply": "Hid Rate.", "ops": [{"op": "hide_column", "column": ["rate"]}]},
    {"reply": "Deleted.", "ops": [{"op": "delete_rows", "rows": 3}]},
    {"reply": "x", "ops": 1},
    {"reply": "x", "ops": [{"op": "add_field", "field": {"x": 1}}]},
    {"reply": "x", "ops": [{"op": "set_filters", "events": [["start"]]}]},
    {"reply": "x", "ops": [{"op": "set_filters", "events": "placed", "date_from": "2024-01-01"}]},
    {"reply": "x", "ops": [{"op": "read_more", "n": "50"}]},
    {"reply": "x", "ops": ["hide rate"]},
    {"reply": {"text": "x"}, "ops": [{"op": ["hide_column"], "column": "rate"}]},
]


@pytest.mark.parametrize("draft", BAD_DRAFTS)
def test_a_malformed_draft_is_dropped_not_a_crash(done_ask, tmp_path, draft):
    """A failed_generation draft broke the strict form, so its types can be anything. Each malformed op is
    dropped and counted; the task finishes and the answer is unchanged."""
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        base = st.current_v()
        tid = st.add_task("refine", [], [], {"text": "hide the rate column, delete row 3", "base_v": base}, -70)
        st.add_chat("hide the rate column, delete row 3", "", "working", task_id=tid)
        task = st.next_task()
        prov = ScriptedProvider([BadOutput(draft=draft)])
        refine.run_ai_refine(st, task, prov.chat, st.plan())
        assert prov.calls == 1 and st.task(tid).status == "done"
        assert st.current_v() == base
        # the reply is kept with the typed message; the event holds only the version and flags
        (e,) = st.chat()
        assert e["reply"] in ("Part of that could not be done.", "I could not tell which row you mean.")
        assert "{" not in e["reply"]
    events, _ = AskStore.events_after(ask_dir, 0, limit=100000)
    refined = [e for e in events if e.get("type") == "refined"][-1]
    assert refined["dropped"] >= 1 and refined["n"] == e["n"] and "reply" not in refined and "label" not in refined


def test_a_good_op_next_to_a_bad_one_is_still_applied(done_ask, tmp_path):
    ask_dir = _copy(done_ask, tmp_path)
    with AskStore(ask_dir) as st:
        base = st.current_v()
        st.add_task("refine", [], [], {"text": "hide the rate column, delete row 3", "base_v": base}, -70)
        task = st.next_task()
        draft = {"reply": "Hid Rate.", "ops": [{"op": "delete_rows", "rows": 3},
                                               {"op": "hide_column", "column": "rate"}]}
        refine.run_ai_refine(st, task, ScriptedProvider([BadOutput(draft=draft)]).chat, st.plan())
        cols = {c["key"]: c for c in table.columns(st, st.current_v())}
        assert st.current_v() != base and cols["rate"].get("hidden")


@pytest.mark.parametrize("op,ok", [
    ({"op": "hide_column", "column": "rate"}, True),
    ({"op": "delete_rows", "rows": [3, 4]}, True),
    ({"op": "delete_rows", "rows": [True]}, False),
    ({"op": "delete_rows", "rows": 3}, False),
    ({"op": "set_filters", "events": ["start"], "event_filter_required": True}, True),
    ({"op": "set_filters", "event_filter_required": "yes"}, False),
    ({"op": "read_more", "n": 50.0}, False),
    ({"op": "sort", "column": "rate", "order": 1}, False),
])
def test_well_formed_checks_the_schema_types(op, ok):
    assert refine._well_formed(op) is ok


def test_rows_named_refuses_rows_that_are_not_a_list():
    assert refine._rows_named({"op": "delete_rows", "rows": 3}, "delete row 3") is False
    assert refine._rows_named({"op": "delete_rows", "rows": [3]}, "delete row 3") is True


def test_a_malformed_draft_does_not_fail_the_ask(indexed_small, ask_runner, tmp_path):
    """Job level: the refine task finishes on the first run; the ask never goes to failed/internal and Groq is
    asked once, not once per resume."""
    oracle = OracleProvider(indexed_small.truth)
    ask_dir = tmp_path / "asks" / "refinedraftj0001"
    with AskStore(ask_dir, create=True) as s:
        s.put("request", synth.Q_JAVA_2024)
        s.put("kind", "question")
    ask_runner(indexed_small, synth.Q_JAVA_2024, oracle, ask_dir=ask_dir)
    assert AskStore.read_state(ask_dir)["state"] in ("done", "partial")
    with AskStore(ask_dir) as s:
        tid = s.add_task("refine", [], [], {"text": "delete row 3", "base_v": s.current_v()}, -70)
    prov = ScriptedProvider([BadOutput(draft={"reply": "x", "ops": [{"op": "delete_rows", "rows": 3}]})],
                            fallback=oracle)
    ask_runner(indexed_small, synth.Q_JAVA_2024, prov, ask_dir=ask_dir)
    state = AskStore.read_state(ask_dir)
    assert state["state"] != "failed", state
    with AskStore(ask_dir) as s:
        assert s.task(tid).status == "done" and s.task(tid).attempts == 1


# ---------------------------------------------------------------------------------------------- #8 lead-in
def _effective(text, plan):
    ops = refine.parse_local(text, plan.columns, plan)
    assert ops and ops[0]["op"] == "set_filters", text
    return ops[0]


@pytest.mark.parametrize("text,events,date_from", [
    ("those placed since 2024", PLACED, "2024-01-01"),
    ("people who started after April 2024", PLACED, "2024-05-01"),
    ("placed in 2024", PLACED, "2024-01-01"),
])
def test_placed_since_on_a_submissions_answer_asks_for_placements(text, events, date_from):
    """Review I #8: "those placed since 2024" on a submissions/interviews answer was a plain date filter, so every
    submission since 2024 answered it. The event is kept, and the search widens to the placements."""
    plan = make_plan(columns=COLS, skills=["java"], events=["submitted", "interview"], event_filter_required=True)
    op = _effective(text, plan)
    assert set(op["events"]) == set(events) and op["event_filter_required"] is True
    assert op["date_from"] == date_from and op["date_meaning"] == "event"
    assert [t["kind"] for t in refine.followup([op], plan, {})] == ["replan"]


def test_started_on_an_any_event_answer_keeps_the_event_and_event_dates():
    plan = make_plan(columns=COLS, skills=["java"], events=[], event_filter_required=False, date_meaning="email")
    op = _effective("people who started after April 2024", plan)
    assert set(op["events"]) == set(PLACED) and op["event_filter_required"] is True
    assert op["date_meaning"] == "event" and op["date_from"] == "2024-05-01"


def test_started_on_a_placements_answer_keeps_its_events_and_needs_no_new_search():
    """The I8 case (a placements answer): only the date changes in effect; "started" does not narrow it to
    starts alone."""
    plan = make_plan(columns=COLS, skills=["java"], events=PLACED, event_filter_required=True)
    op = _effective("only people who started after April 2024", plan)
    assert set(op["events"]) == set(PLACED) and op["date_from"] == "2024-05-01"
    assert refine.followup([op], plan, {}) == []


def test_a_mixed_answer_narrows_to_its_own_events_of_that_kind():
    plan = make_plan(columns=COLS, skills=["java"], events=["submitted", "interview", "start"],
                     event_filter_required=True)
    op = _effective("people who started in 2024", plan)
    assert op["events"] == ["start"] and refine.followup([op], plan, {}) == []
    op = _effective("those interviewed since March 2024", plan)
    assert op["events"] == ["interview"] and op["date_from"] == "2024-03-01"


def test_ai_edit_cell_names_its_row_as_a_list():
    """The flat REFINE schema has only "rows"; an edit_cell with one row id becomes "row", so a value the user
    typed can be written, and two row ids are never guessed between."""
    one = refine._clean_op(fake_ai.full_op(op="edit_cell", rows=[7], column="rate", value="$99/hr"))
    assert one.get("row") == 7 and "rows" not in one
    two = refine._clean_op(fake_ai.full_op(op="edit_cell", rows=[7, 8], column="rate", value="$99/hr"))
    assert "row" not in two and "rows" not in two
