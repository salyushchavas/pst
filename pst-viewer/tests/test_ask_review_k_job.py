"""Review of live round J, group D: Stop holds a task a paused round left running, and the time estimate counts
calls the way the job really makes them (whole units, never part of one)."""

from __future__ import annotations

import json
import time
from datetime import date

import synth
from fake_ai import FakeClock
from test_ask_review_j_job import TARGET, _Cutter

from pstviewer import askjob
from pstviewer.askstore import MAX_TASK_ATTEMPTS, AskStore, JobLimits, Ranked, Unit
from pstviewer.sessions import Manager


def _state(ask_dir) -> dict:
    return json.loads((ask_dir / "state.json").read_text())


# ---------------------------------------------------------------------------------------------- Stop while paused
def test_stop_while_paused_holds_the_task_the_pause_left_running(indexed_small, ask_runner):
    """A cut-off answer, then the daily limit: the pause leaves the task running with its try counted (J-E2). Stop
    while the ask waits held only pending tasks, so the next round (one a follow-up change starts) sent that unit
    to the AI again and paused the stopped ask once more. Now that round holds it, and Continue gives it back
    with its tries kept."""
    clock = FakeClock()
    prov = _Cutter(indexed_small.truth, clock=clock, quota_on_retry=True)
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, clock=clock)
    assert code == askjob.EXIT_PAUSED
    Manager._hold(ask_dir)                                  # the user presses Stop while the ask waits
    with AskStore(ask_dir) as s:
        tries = [t.attempts for t in s.tasks(kinds=("extract",)) if t.unit_ids == [TARGET]]
        s.add_task("ops", [], [], {}, -100)                 # a follow-up change starts another round
    sent = len(prov.log)
    clock.now = _state(ask_dir)["resume_at"] + 1
    code, _ = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, clock=clock, ask_dir=ask_dir)
    assert not [x for x in prov.log[sent:] if x[0] == (TARGET,)]
    assert code == askjob.EXIT_DONE and _state(ask_dir)["state"] == "partial"
    with AskStore(ask_dir) as s:
        mine = [t for t in s.tasks(kinds=("extract",)) if t.unit_ids == [TARGET]]
        assert [t.status for t in mine] == ["held"] and [t.attempts for t in mine] == tries
        s.put("stopped", False)                             # Continue
        s.release_held()
        mine = [t for t in s.tasks(kinds=("extract",)) if t.unit_ids == [TARGET]]
        assert [t.status for t in mine] == ["pending"] and [t.attempts for t in mine] == tries


def test_reset_running_holds_only_extract_tasks_of_a_stopped_ask(new_ask):
    _, st = new_ask("Java placements in 2024")
    ids = {kind: st.add_task(kind, [], [], {}, 0) for kind in ("extract", "refine")}
    worn = st.add_task("extract", [], [], {}, 0)
    for _ in range(3):
        st.next_task()
    st.conn.execute("UPDATE tasks SET attempts=? WHERE task_id=?", (MAX_TASK_ATTEMPTS + 1, worn))
    st.put("stopped", True)
    st.reset_running()
    assert {t.task_id: t.status for t in st.tasks()} == {ids["extract"]: "held", ids["refine"]: "pending",
                                                          worn: "failed"}
    assert st.task(ids["extract"]).attempts == 1


def test_reset_running_gives_running_tasks_back_when_not_stopped(new_ask):
    _, st = new_ask("Java placements in 2024")
    task = st.add_task("extract", [], [], {}, 0)
    st.next_task()
    st.reset_running()
    assert st.task(task).status == "pending" and st.task(task).attempts == 1


# ---------------------------------------------------------------------------------------------- the time estimate
def _unit(i: int, emails: int, est: int) -> Unit:
    return Unit(unit_id=f"U{i}", conv=f"c{i}", part=0, rank=i, item_ids=list(range(emails)), blobs=[], est_tokens=est,
                multi_candidate=False, cids=[], match="", title="", first_date="", last_date="", text_sha="")


def _eta(new_ask, tmp_path, built, queued=0, read=False):
    ask_dir, st = new_ask("Java placements in 2024")
    st.add_units(built, [], [])
    for u in built if read else []:
        st.set_unit_status(u.unit_id, "read")
    st.save_ranked([Ranked(conv=f"q{i}", rank=i, score=1.0, match="", item_ids=[], cids=[], title="", first_date="",
                           last_date="") for i in range(queued)])
    job = askjob._Job(ask_dir, tmp_path, provider=None, ledger_path=tmp_path / "l.json", deadline=0,
                      limits=JobLimits.from_config(), debug=False, today=date(2024, 7, 1), clock=FakeClock())
    try:
        return job.eta()[0]
    finally:
        job.close()


def test_eta_counts_one_call_for_each_conversation_whose_answer_fills_the_room(new_ask, tmp_path):
    """24 conversations of 4 emails at about 900 tokens each (the live S1 shape and the code's own typical
    conversation). Two of them expect about 2,000 answer tokens, more than the 1,900 of room, and askread never
    splits a unit, so each goes alone: 24 calls at one a minute. The old estimate said about 13 minutes."""
    seconds = _eta(new_ask, tmp_path, [_unit(i, 4, 900) for i in range(1, 25)])
    assert 22 * 60 <= seconds <= 26 * 60


def test_eta_splits_the_queued_groups_as_askread_does(new_ask, tmp_path):
    """Units of 3 emails and 600 tokens are queued 3 a task (1,800 tokens of email text); 3 x 3 x 250 answer
    tokens do not fit the room, so each task goes as a call of 2 and a call of 1: 16 calls for 24, not 12."""
    seconds = _eta(new_ask, tmp_path, [_unit(i, 3, 600) for i in range(1, 25)])
    assert seconds == 16 * 60


def test_eta_small_units_still_share_calls(new_ask, tmp_path):
    """Unchanged where units are small: 2-email units of 400 tokens go 3 a call, a little under one call a
    minute."""
    seconds = _eta(new_ask, tmp_path, [_unit(i, 2, 400) for i in range(1, 25)])
    assert 6 * 60 <= seconds <= 9 * 60


def test_eta_counts_queued_conversations_as_the_ones_already_cut(new_ask, tmp_path):
    """Queued conversations count as the mean conversation cut so far (here 4 emails, 900 tokens): read ones
    teach the shape, and 24 queued ones take about as long as 24 unread ones."""
    seconds = _eta(new_ask, tmp_path, [_unit(i, 4, 900) for i in range(1, 7)], queued=24, read=True)
    assert 22 * 60 <= seconds <= 26 * 60


def test_eta_with_nothing_cut_yet_uses_the_typical_conversation(new_ask, tmp_path):
    seconds = _eta(new_ask, tmp_path, [], queued=24)
    assert 22 * 60 <= seconds <= 26 * 60


def test_eta_stays_fast_for_a_big_ask(new_ask, tmp_path):
    """The progress label recomputes this after every task: 5,000 queued conversations must not batch 5,000
    placeholder units each time."""
    start = time.perf_counter()
    seconds = _eta(new_ask, tmp_path, [_unit(i, 4, 900) for i in range(1, 31)], queued=5000)
    assert time.perf_counter() - start < 1.0
    assert seconds >= 5000 * 60
