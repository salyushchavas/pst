"""Paid plan: the same emails are read in bigger batches, so the instructions are sent far less often."""

from __future__ import annotations

import dataclasses

import pytest

from fake_ai import FakeClock
from pstviewer import askjob, askread
from pstviewer.aitypes import ChatResult, RateHeaders, Usage
from pstviewer.askstore import JobLimits, Unit
from pstviewer.ratelimit import Ledger, Limiter

FREE = {"tpm": 8000, "rpd": 1000, "tpd": 200_000}


def _limiter(tmp_path, clock, *, paid):
    lim = Limiter(Ledger(tmp_path / "ai-ledger.json", "openai/gpt-oss-120b"), clock=clock, sleep=clock.sleep,
                  owner_set=(), **FREE)
    if paid:
        h = RateHeaders(limit_tokens=250_000, limit_requests=500_000, remaining_requests=499_999,
                        remaining_tokens=248_500, at=clock())
        lim.after(ChatResult(data={}, usage=Usage(prompt=1000, completion=500), headers=h))
    return lim


def _job(tmp_path, *, paid, batch_set=frozenset()):
    clock = FakeClock()
    job = askjob._Job.__new__(askjob._Job)
    job.limits = dataclasses.replace(JobLimits.from_config(), batch_set=frozenset(batch_set))
    job.limiter = _limiter(tmp_path, clock, paid=paid)
    return job


def _units(n, *, emails=4, tokens=900):
    return [Unit(unit_id=f"E{i}", conv=f"c{i}", part=0, rank=i, item_ids=list(range(emails)), blobs=[],
                 est_tokens=tokens, multi_candidate=False, cids=[], match="", title="", first_date="",
                 last_date="", text_sha="") for i in range(n)]


def _calls(limits, units):
    room = askread.max_output(limits, None) - askread.REASONING_ROOM
    return askread.make_batches(units, data_budget=limits.data_tokens, per_call=limits.units_per_call,
                                answer_room=room, answer_rate=askread.ANSWER_PER_EMAIL)


def test_free_plan_keeps_the_settings(tmp_path):
    job = _job(tmp_path, paid=False)
    assert job.limits == job._base_limits
    assert job.limits.units_per_call == 3 and job.limits.data_tokens == 2600


def test_paid_plan_reads_in_bigger_batches(tmp_path):
    job = _job(tmp_path, paid=True)
    got = job.limits
    assert got.units_per_call == askjob.PAID_BATCH["units_per_call"]
    assert got.data_tokens == askjob.PAID_BATCH["data_tokens"]
    assert got.max_request_tokens == askjob.PAID_BATCH["max_request_tokens"]
    assert got.max_output_tokens == askjob.PAID_BATCH["max_output_tokens"]
    # nothing else changes: how conversations are cut, how many are read
    for name in ("unit_tokens", "resume_tokens", "max_units", "wave", "tpm"):
        assert getattr(got, name) == getattr(job._base_limits, name)


def test_sizes_the_owner_set_stay_as_set(tmp_path):
    job = _job(tmp_path, paid=True, batch_set={"units_per_call", "max_output_tokens"})
    assert job.limits.units_per_call == job._base_limits.units_per_call
    assert job.limits.max_output_tokens == job._base_limits.max_output_tokens
    assert job.limits.data_tokens == askjob.PAID_BATCH["data_tokens"]


def test_setting_new_limits_forgets_the_grown_ones(tmp_path):
    job = _job(tmp_path, paid=True)
    assert job.limits.units_per_call == askjob.PAID_BATCH["units_per_call"]
    job.limits = dataclasses.replace(job._base_limits, batch_set=frozenset({"units_per_call"}))
    assert job.limits.units_per_call == 3


def test_same_emails_in_far_fewer_requests(tmp_path):
    units = _units(60)
    free = _calls(_job(tmp_path / "f", paid=False).limits, units)
    paid = _calls(_job(tmp_path / "p", paid=True).limits, units)
    # every unit is read once either way
    assert sorted(u for b in free for u in b) == sorted(u for b in paid for u in b) == sorted(u.unit_id for u in units)
    assert len(paid) * 2 <= len(free)


def _store_units(st, n, *, cpt, data_each):
    """n units whose blocks hold about data_each tokens at the ledger's rate cpt (as units.build_units counts)."""
    import math
    from pstviewer.askstore import Block
    units, blocks = [], []
    for i in range(n):
        text = ("Kavya Raghunathan joined Northwind as a Java developer at 85 per hour. " * 400)
        text = text[:int(data_each * cpt) - 40]
        est = math.ceil(len(text) / cpt) + 8
        u = _units(1)[0]
        u = dataclasses.replace(u, unit_id=f"E{i + 1}", conv=f"c{i}", rank=i, item_ids=[i + 1], est_tokens=est)
        units.append(u)
        blocks.append(Block(block_id=f"E{i + 1}.B1", unit_id=u.unit_id, item_id=i + 1, blob=None, kind="text",
                            seq=1, text=text))
    st.add_units(units, blocks, [])
    return units


@pytest.mark.parametrize("cpt", [2.5, 3.2, 3.54, 4.0, 4.5])
def test_a_full_paid_batch_is_sent_whole_at_any_learned_rate(new_ask, tmp_path, cpt):
    """A batch packed to the paid sizes is never "too large" when its request is counted: the request is
    counted at 3.2 characters a token, the units at the ledger's learned rate (2.5 to 4.5)."""
    from conftest import make_plan
    from pstviewer import verify
    limits = _job(tmp_path, paid=True).limits
    _, st = new_ask("Java placements in 2024")
    plan = make_plan(skills=["java"])
    st.save_plan(plan)
    units = _store_units(st, 12, cpt=cpt, data_each=900)
    groups = askread.make_batches(units, data_budget=limits.data_tokens, per_call=limits.units_per_call)
    assert len(groups[0]) >= 7
    by_id = {u.unit_id: u for u in units}
    for g in groups:
        st.add_task("extract", g, [], {}, 0)
        task = st.next_task()
        batch = [by_id[i] for i in g]
        got, req, step = askread._prepare(st, task, plan, verify.context(st, None, batch, plan), limits, None)
        assert step is None or step[1] != "too large", (cpt, len(g), step)
        if req is not None:
            assert req.est_input_tokens + req.max_output_tokens <= limits.max_request_tokens
        st.finish_task(task.task_id, "done", "test")


def test_owner_sizes_never_make_batches_too_large(tmp_path):
    """A request size or minute cap the owner set keeps every grown size inside it."""
    for batch_set in ({"max_request_tokens"}, set()):
        job = _job(tmp_path / str(len(batch_set)), paid=True, batch_set=batch_set)
        if not batch_set:
            job.limiter.tpm = 20_000        # a small stated minute limit on a paid plan
            job.limits = job._base_limits
        got, base = job.limits, job._base_limits
        if got.data_tokens > base.data_tokens:          # grown: it fits the request with room to spare
            assert got.data_tokens * askjob.PAID_CPT_MARGIN + askjob.PAID_RESERVE + got.max_output_tokens \
                <= got.max_request_tokens
        else:                                           # no room to grow: the settings' sizes, unchanged
            assert (got.data_tokens, got.units_per_call) == (base.data_tokens, base.units_per_call)
        assert got.max_request_tokens <= max(base.max_request_tokens, 20_000 * 0.9 / 3 if not batch_set else 0)


def test_a_written_answer_keeps_its_room_on_a_paid_plan(tmp_path):
    job = _job(tmp_path, paid=True)
    job.provider = None
    total, room = job.answer_room()
    assert room == job._base_limits.max_output_tokens
    assert total == max(job._base_limits.max_request_tokens, askjob.ANSWER_PAID_REQUEST)



def _read(new_ask, n_units, n_rows):
    from conftest import make_plan
    from fake_ai import fast_limits
    from pstviewer import verify
    _, st = new_ask("Java placements in 2024")
    plan = make_plan(skills=["java"])
    st.save_plan(plan)
    units = _units(n_units, emails=1, tokens=300)
    st.add_units(units, [], [])
    st.add_task("extract", [u.unit_id for u in units], [], {}, 0)
    task = st.next_task()

    def call(req):
        return ChatResult(data={"rows": [{} for _ in range(n_rows)]}, usage=Usage(prompt=100, completion=60))

    limits = fast_limits(max_request_tokens=60_000, max_output_tokens=20_000, data_tokens=20_000, units_per_call=8)
    askread.read_batch(st, task, plan, call, verify.context(st, None, units, plan), 1, limits)
    return [n["reason"] for n in st.get("batch_notes", []) or []]


def test_a_big_batch_keeps_rows_for_each_conversation(new_ask):
    # three conversations: 40 rows kept, as before; eight: three times that
    assert "more rows than expected in this batch" in _read(new_ask, 3, 41)
    assert "more rows than expected in this batch" not in _read(new_ask, 8, 100)
    assert "more rows than expected in this batch" in _read(new_ask, 8, 121)


def _one_task(new_ask, n_units):
    from conftest import make_plan
    from pstviewer import verify
    _, st = new_ask("Java placements in 2024")
    plan = make_plan(skills=["java"])
    st.save_plan(plan)
    units = _units(n_units, emails=1, tokens=300)
    st.add_units(units, [], [])
    st.add_task("extract", [u.unit_id for u in units], [], {}, 0)
    return st, plan, units, st.next_task(), verify.context(st, None, units, plan)


def test_a_refused_batch_is_read_again_in_halves(new_ask):
    from fake_ai import fast_limits, make_error
    from pstviewer.aitypes import Refused
    st, plan, units, task, ctx = _one_task(new_ask, 8)

    def call(req):
        raise make_error(Refused)

    limits = fast_limits(max_request_tokens=60_000, max_output_tokens=20_000, data_tokens=20_000, units_per_call=8)
    askread.read_batch(st, task, plan, call, ctx, 1, limits)
    queued = [t for t in st.tasks(kinds=("extract",)) if t.status == "pending"]
    assert sorted(len(t.unit_ids) for t in queued) == [4, 4]
    assert not [u for u in st.units() if u.status == "failed"]


def test_one_conversation_keeps_its_last_retry_with_more_room(new_ask):
    from fake_ai import fast_limits, make_error
    from pstviewer.aitypes import BadOutput
    st, plan, units, task, ctx = _one_task(new_ask, 1)
    rooms = []

    def call(req):
        rooms.append(req.max_output_tokens)
        if len(rooms) < 3:
            raise make_error(BadOutput)
        return ChatResult(data={"rows": []}, usage=Usage(prompt=100, completion=60))

    limits = fast_limits(max_request_tokens=16_000, max_output_tokens=4000)
    askread.read_batch(st, task, plan, call, ctx, 1, limits)
    assert rooms == [4000, 4000, 6000]
    assert [u.status for u in st.units()] == ["read"]
