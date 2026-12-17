"""Live round J, group E: the day's probe covers a whole task, a cut-off answer counts as an attempt, the learned
output cap is used before sending, and the time estimate follows the measured call shape."""

from __future__ import annotations

import json
from datetime import date

import fake_ai
import pytest
import synth
from conftest import make_plan
from fake_ai import FakeClock, OracleProvider

from pstviewer import askjob, askread, llm, verify
from pstviewer.aitypes import ChatRequest, ChatResult, OutputTruncated, QuotaExhausted, Usage
from pstviewer.askstore import AskStore, JobLimits, Unit
from pstviewer.ratelimit import PROBE_SECONDS, Ledger, Limiter

TARGET = "U15"


def _state(ask_dir) -> dict:
    return json.loads((ask_dir / "state.json").read_text())


def _ids(req) -> tuple:
    _, units, _ = fake_ai.parse_extract(req)
    return tuple(u["unit"] for u in units)


class _Cutter:
    """The perfect reader, except that any answer for TARGET is cut off; with `quota_on_retry` the single-unit
    retry with more room meets the service's own daily limit instead."""
    name, model = "cut", "cut-model"

    def __init__(self, truth, clock=None, quota_on_retry=False):
        self.oracle, self.clock, self.quota_on_retry = OracleProvider(truth), clock, quota_on_retry
        self.log: list[tuple] = []

    def chat(self, req):
        if req.purpose == "extract":
            ids = _ids(req)
            if TARGET in ids:
                if self.quota_on_retry and ids == (TARGET,) and req.max_output_tokens > 2500:
                    self.log.append((ids, req.max_output_tokens, "quota"))
                    raise QuotaExhausted(resume_at=self.clock() + 600, source="groq")
                self.log.append((ids, req.max_output_tokens, "cut"))
                raise OutputTruncated(usage=Usage(prompt=req.est_input_tokens, completion=req.max_output_tokens,
                                                  reasoning=400))
            self.log.append((ids, req.max_output_tokens, "ok"))
        return self.oracle.chat(req)


def _rounds(session, runner, prov, clock, limits, n=40):
    code, ask_dir = runner(session, synth.Q_JAVA_2024, prov, clock=clock, limits=limits)
    if _state(ask_dir).get("why") == "confirm":
        # a free-plan read larger than the day's allowance shows its cost first (r2-product-1): Start is pressed,
        # as sessions.continue_ask does
        with AskStore(ask_dir) as st:
            st.put("stopped", False)
            st.put("confirmed", True)
        code, _ = runner(session, synth.Q_JAVA_2024, prov, clock=clock, limits=limits, ask_dir=ask_dir)
    for _ in range(n):
        if code != askjob.EXIT_PAUSED:
            break
        clock.now = _state(ask_dir)["resume_at"] + 1
        code, _ = runner(session, synth.Q_JAVA_2024, prov, clock=clock, limits=limits, ask_dir=ask_dir)
    return code, ask_dir


def test_probe_covers_the_whole_task_so_a_cut_off_unit_is_given_up_not_resent(indexed_small, ask_runner):
    """Live qwen: past the day's soft limit one request goes every 10 minutes. A single unit whose answer was cut
    off had its retry refused by the ledger, the pause gave the attempt back, and the same request went out every
    10 minutes for hours. Now the retry goes under the same probe, the unit is marked not read, and the ask moves
    on to the end."""
    clock = FakeClock()
    prov = _Cutter(indexed_small.truth)
    code, ask_dir = _rounds(indexed_small, ask_runner, prov, clock, fake_ai.fast_limits(tpd=30_000))
    assert code == askjob.EXIT_DONE and _state(ask_dir)["state"] == "partial"
    alone = [x for x in prov.log if x[0] == (TARGET,)]
    assert [x[1] for x in alone] == [2500, 4000]          # first try and one with more room, nothing after
    with AskStore(ask_dir) as s:
        assert {u.unit_id for u in s.units("failed")} == {TARGET}
        assert s.unit_counts()["unread"] == 0


def test_a_pause_after_a_cut_off_answer_keeps_the_attempt(indexed_small, ask_runner):
    """A real daily limit right after a cut-off answer still pauses, but the try counts: the task is retired after
    MAX_TASK_ATTEMPTS and its unit marked not read, instead of being sent again after every pause."""
    clock = FakeClock()
    prov = _Cutter(indexed_small.truth, clock=clock, quota_on_retry=True)
    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, clock=clock)
    while code == askjob.EXIT_PAUSED and _state(ask_dir)["why"] == "quota":
        with AskStore(ask_dir) as s:
            mine = [t for t in s.tasks(kinds=("extract",)) if t.unit_ids == [TARGET]]
            assert mine and mine[0].status == "running" and mine[0].attempts >= 1
        clock.now = _state(ask_dir)["resume_at"] + 1
        code, _ = ask_runner(indexed_small, synth.Q_JAVA_2024, prov, clock=clock, ask_dir=ask_dir)
    assert code == askjob.EXIT_DONE and _state(ask_dir)["state"] == "partial"
    assert len([x for x in prov.log if x[2] == "quota"]) == 4          # MAX_TASK_ATTEMPTS + 1 tries, then retired
    with AskStore(ask_dir) as s:
        assert {u.unit_id for u in s.units("failed")} == {TARGET}


def test_a_pause_before_any_answer_still_gives_the_attempt_back(indexed_small, ask_runner):
    """Unchanged: a daily limit met before the service answered the task does not count against it."""
    clock = FakeClock()

    class Quota(OracleProvider):
        def __init__(self, truth):
            super().__init__(truth)
            self.left = 1

        def chat(self, req):
            if req.purpose == "extract" and self.left:
                self.left -= 1
                raise QuotaExhausted(resume_at=clock() + 600, source="groq")
            return super().chat(req)

    code, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, Quota(indexed_small.truth), clock=clock)
    assert code == askjob.EXIT_PAUSED
    with AskStore(ask_dir) as s:
        assert not s.tasks(status="running")
        pending = s.tasks(status="pending", kinds=("extract",))
        assert pending and all(t.attempts == 0 for t in pending)


# ---------------------------------------------------------------------------------------------- the probe itself
def test_probe_per_task_lasts_until_released(tmp_path):
    clock = FakeClock()
    led = Ledger(tmp_path / "l.json", "m")
    for i in range(10):
        led.record(prompt=19_000, cached=0, completion=500, t=clock() - 3600 + i * 60)   # past the soft limit
    lim = Limiter(led, tpm=100_000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep, probe_per_task=True)
    assert lim.before(4000) == 0
    lim.spent(prompt=3000, completion=1000)                 # cut off
    lim.request_over()
    assert lim.before(4000) == 0                             # the task's own resend goes under the same probe
    lim.request_over()
    lim.release_probe()                                      # the task is over
    with pytest.raises(QuotaExhausted):
        lim.before(4000)
    clock.advance(PROBE_SECONDS + 1)
    assert lim.before(4000) == 0


# ---------------------------------------------------------------------------------------------- the output cap
def _unit(uid: str, emails: int) -> Unit:
    return Unit(unit_id=uid, conv=f"c{uid}", part=0, rank=0, item_ids=list(range(emails)), blobs=[], est_tokens=300,
                multi_candidate=False, cids=[], match="", title=uid, first_date="", last_date="", text_sha="")


def _read(new_ask, units, cap, answer):
    _, st = new_ask("Java placements in 2024")
    plan = make_plan(skills=["java"])
    st.save_plan(plan)
    st.add_units(units, [], [])
    st.add_task("extract", [u.unit_id for u in units], [], {}, 0)
    task = st.next_task()
    sent = []

    def call(req):
        sent.append(req.max_output_tokens)
        return answer(req)

    askread.read_batch(st, task, plan, call, verify.context(st, None, units, plan), 1, fake_ai.fast_limits(),
                       lambda: cap)
    return st, sent


def test_a_cut_off_unit_is_not_resent_when_the_cap_allows_no_more_room(new_ask):
    """The service caps output at 1000 tokens a request: the 'more room' retry would be the same request, cut off
    again. It is skipped and the unit is marked not read after one call."""
    def cut(req):
        raise OutputTruncated(usage=Usage(prompt=1000, completion=1000, reasoning=300))

    st, sent = _read(new_ask, [_unit("U1", 6)], 1000, cut)
    assert sent == [1000]
    assert [u.unit_id for u in st.units("failed")] == ["U1"]


def test_the_batch_is_split_against_the_capped_answer_room(new_ask):
    """With a 1000-token cap, two units of 2 emails (about 1000 answer tokens) do not fit the 400 tokens of room
    left after reasoning: the batch is split before it is sent."""
    def never(req):
        raise AssertionError("sent")

    st, sent = _read(new_ask, [_unit("U1", 2), _unit("U2", 2)], 1000, never)
    assert sent == []
    assert any(t.note == "answer too long" for t in st.tasks(kinds=("extract",)))


def test_llm_call_reserves_only_the_capped_output():
    class Spy:
        ledger = type("L", (), {"chars_per_token": staticmethod(lambda: 3.2)})()

        def __init__(self):
            self.est = []
            self.clock = FakeClock()

        def before(self, est):
            self.est.append(est)
            return 0

        def after(self, result, chars=0):
            pass

        def request_over(self):
            pass

    class Capped:
        name, model, output_cap = "x", "m", 1000

        def chat(self, req):
            return ChatResult(data={}, usage=Usage(prompt=10, completion=10))

    spy = Spy()
    req = ChatRequest(purpose="extract", system="s", user="u", schema_name="extract", schema={"type": "object"},
                      max_output_tokens=2500, effort="low", est_input_tokens=500)
    llm.call(Capped(), spy, req, should_stop=lambda: False, on_wait=lambda s, w: None)
    assert spy.est == [1500]


# ---------------------------------------------------------------------------------------------- the time estimate
def test_eta_follows_the_measured_call_shape(new_ask, tmp_path):
    """Live S1 (24 conversations, about 4 emails each) took about 17 minutes; the old estimate said about 4.5. At
    the free plan's 8,000 tokens a minute each call (about 1,250 fixed tokens, the emails, about 250 answer
    tokens an email and 330 of reasoning) leaves no room for a second one in the same minute."""
    ask_dir, st = new_ask("Java placements in 2024")
    st.add_units([_unit(f"U{i}", 4) for i in range(1, 25)], [], [])
    limits = JobLimits.from_config()
    job = askjob._Job(ask_dir, tmp_path, provider=None, ledger_path=tmp_path / "l.json", deadline=0,
                      limits=limits, debug=False, today=date(2024, 7, 1), clock=FakeClock())
    try:
        seconds, _ = job.eta()
    finally:
        job.close()
    assert 11 * 60 <= seconds <= 18 * 60
