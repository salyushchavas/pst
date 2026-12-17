"""Groq's paid plan needs no settings: the limiter takes the limits Groq states in its answers (per-minute tokens,
daily requests), drops the free plan's daily token allowance when those limits are above the free plan's, keeps
the owner's settings as caps, and remembers the stated limits for the next process and for the panel."""

import json

import pytest

from fake_ai import FakeClock
from pstviewer import askjob, config, ratelimit
from pstviewer.aitypes import ChatResult, QuotaExhausted, RateHeaders, RateLimited, Usage
from pstviewer.ratelimit import DAY, LIMITS_MAX_AGE, Ledger, Limiter

MODEL = "openai/gpt-oss-120b"
FREE = {"tpm": 8000, "rpd": 1000, "tpd": 200_000}


def answer(clock, *, tpm=None, rpd=None, prompt=1000, completion=500) -> ChatResult:
    h = RateHeaders(limit_tokens=tpm, limit_requests=rpd, remaining_requests=(rpd - 1) if rpd else None,
                    remaining_tokens=(tpm - prompt - completion) if tpm else None, at=clock())
    return ChatResult(data={}, usage=Usage(prompt=prompt, completion=completion), headers=h)


def limiter(tmp_path, clock, owner_set=(), **settings) -> Limiter:
    return Limiter(Ledger(tmp_path / "ai-ledger.json", MODEL), clock=clock, sleep=clock.sleep,
                   owner_set=owner_set, **{**FREE, **settings})


@pytest.fixture()
def clock():
    return FakeClock()


def test_before_any_answer_the_settings_apply(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    assert (lim.tpm, lim.rpd, lim.tpd, lim.plan()) == (8000, 1000, 200_000, "free")


def test_paid_limits_stated_lift_the_daily_allowance(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    assert (lim.tpm, lim.rpd, lim.tpd, lim.plan()) == (250_000, 500_000, None, "paid")
    # Far past the free plan's 200,000 a day: never paused for the day.
    for _ in range(300):
        clock.advance(1)
        lim._count(clock(), prompt=4000, cached=0, completion=2000)
    assert lim.ledger.window(clock())["tokens"] > 1_000_000
    assert lim._check_day(clock(), 6000) is False
    al = lim.allowance()
    assert al["tokens_left"] is None and al["plan"] == "paid" and al["resume_at"] is None
    json.dumps(al, allow_nan=False)          # the panel's JSON: no Infinity


def test_paid_minute_budget_does_not_wait_like_the_free_plan(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    for _ in range(10):                      # 10 requests of 6,500 in one minute: 65,000 < 0.9 x 250,000
        assert lim.before(6500) == 0
        lim._count(clock(), prompt=6000, cached=0, completion=500)
    free = limiter(tmp_path / "f", clock)
    free._count(clock(), prompt=6000, cached=0, completion=500)
    assert free.before(6500) > 0             # the free plan's 8,000 a minute waits after one


def test_free_limits_stated_keep_the_free_daily_allowance(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=8000, rpd=1000))
    assert (lim.tpm, lim.rpd, lim.tpd, lim.plan()) == (8000, 1000, 200_000, "free")


def test_lower_free_limits_stated_are_used(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=6000, rpd=500))
    assert (lim.tpm, lim.rpd, lim.tpd) == (6000, 500, 200_000)


def test_owner_settings_are_caps(tmp_path, clock):
    lim = limiter(tmp_path, clock, owner_set={"tpm", "tpd"}, tpm=50_000, tpd=2_000_000)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    assert lim.tpm == 50_000                 # the owner's lower per-minute cap wins
    assert lim.rpd == 500_000                # not set by the owner: Groq's
    assert lim.tpd == 2_000_000              # the owner's daily spending cap is kept on the paid plan
    assert lim.plan() == "paid"
    lim2 = limiter(tmp_path / "b", clock, owner_set={"tpm"}, tpm=300_000)
    lim2.after(answer(clock, tpm=250_000, rpd=500_000))
    assert lim2.tpm == 250_000               # never more than Groq allows


def test_owner_daily_cap_pauses_on_the_paid_plan(tmp_path, clock):
    lim = limiter(tmp_path, clock, owner_set={"tpd"}, tpd=20_000)
    lim.after(answer(clock, tpm=250_000, rpd=500_000, prompt=15_000, completion=5000))
    clock.advance(120)
    assert lim.before(4000) == 0             # over the cap: this one goes as the day's probe
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    clock.advance(1)
    with pytest.raises(QuotaExhausted):
        lim.before(4000)                     # the probe is used: paused, as on the free plan


def test_stated_limits_are_remembered_by_the_next_process_and_the_panel(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    nxt = limiter(tmp_path, clock)           # a later round, or app._allowance for the panel
    assert (nxt.tpm, nxt.rpd, nxt.tpd, nxt.plan()) == (250_000, 500_000, None, "paid")
    assert nxt.allowance()["plan"] == "paid"


def test_stated_limits_go_stale(tmp_path, clock):
    limiter(tmp_path, clock).after(answer(clock, tpm=250_000, rpd=500_000))
    clock.advance(LIMITS_MAX_AGE + 60)
    old = limiter(tmp_path, clock)
    assert (old.tpm, old.rpd, old.tpd, old.plan()) == (8000, 1000, 200_000, "free")


def test_a_downgrade_is_learned_from_the_next_answer(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    clock.advance(30)
    lim.after(answer(clock, tpm=8000, rpd=1000))
    assert (lim.tpm, lim.rpd, lim.tpd, lim.plan()) == (8000, 1000, 200_000, "free")
    assert limiter(tmp_path, clock).plan() == "free"


def test_a_429_states_limits_too(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    err = RateLimited("Rate limit reached.")
    err.headers = RateHeaders(limit_tokens=250_000, limit_requests=500_000, at=clock())
    err.retry_s, err.day_signal = 2.0, False
    assert lim.on_rate_limited(err) == pytest.approx(3.0)
    assert lim.plan() == "paid"


def test_partial_headers_keep_the_other_value(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    clock.advance(5)
    lim.after(answer(clock, tpm=None, rpd=500_000))
    assert lim.tpm == 250_000
    assert limiter(tmp_path, clock).tpm == 250_000


@pytest.mark.parametrize("bad", [0, -5, "x", None, float("inf"), True])
def test_unreadable_stored_limits_are_ignored(tmp_path, clock, bad):
    path = tmp_path / "ai-ledger.json"
    path.write_text(json.dumps({"v": 2, "models": {MODEL: {"entries": [], "limits":
                                                         {"tpm": bad, "rpd": bad, "at": clock()}}}},
                               default=str))
    lim = limiter(tmp_path, clock)
    assert (lim.tpm, lim.rpd, lim.tpd) == (8000, 1000, 200_000)


def test_unchanged_limits_are_not_rewritten_every_answer(tmp_path, clock, monkeypatch):
    lim = limiter(tmp_path, clock)
    writes = []
    real = lim.ledger.state_limits
    monkeypatch.setattr(lim.ledger, "state_limits", lambda **kw: (writes.append(kw), real(**kw)))
    for _ in range(20):
        clock.advance(10)
        lim.after(answer(clock, tpm=250_000, rpd=500_000))
    assert len(writes) == 1
    clock.advance(ratelimit.LIMITS_REFRESH)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    assert len(writes) == 2


def test_ledger_entries_and_limits_live_together(tmp_path, clock):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    data = json.loads((tmp_path / "ai-ledger.json").read_text())
    entry = data["models"][MODEL]
    assert entry["limits"]["tpm"] == 250_000 and entry["limits"]["rpd"] == 500_000
    assert len(entry["entries"]) == 1
    clock.advance(DAY + 10)                  # old request counts age out; the limits stay (until stale)
    lim._count(clock(), prompt=10, cached=0, completion=10)
    entry = json.loads((tmp_path / "ai-ledger.json").read_text())["models"][MODEL]
    assert len(entry["entries"]) == 1 and entry["limits"]["tpm"] == 250_000


def test_job_labels_follow_the_plan():
    class _Lim:
        def __init__(self, paid):
            self.paid = paid

    job = askjob._Job.__new__(askjob._Job)
    job.limiter = _Lim(True)
    assert job._paid() is True
    job.limiter = _Lim(False)
    assert job._paid() is False
    job.limiter = None
    assert job._paid() is False
    for text in (askjob.LABEL_PAUSED_LIMIT, askjob.WHY_LIMIT, askjob.LABEL_PAUSED_CAP, askjob.WHY_CAP,
                 askjob.MAY_PAUSE_CAP):
        assert "free" not in text


def test_job_limits_carry_the_owner_settings(monkeypatch):
    from pstviewer import config
    from pstviewer.askstore import JobLimits
    monkeypatch.setattr(config, "GROQ_LIMITS_SET", frozenset({"tpd"}))
    assert JobLimits.from_config().owner_set == frozenset({"tpd"})


def test_settings_alone_never_mean_paid(tmp_path, clock):
    # A setting the owner did not set (a default, or a caller's own number) is not a paid plan.
    lim = limiter(tmp_path, clock, tpm=100_000, rpd=50_000)
    assert lim.plan() == "free" and lim.tpd == 200_000


def test_owner_set_paid_limits_mean_paid_before_any_answer(tmp_path, clock):
    lim = limiter(tmp_path, clock, owner_set={"tpm"}, tpm=250_000)
    assert lim.plan() == "paid" and lim.tpd is None
    lim = limiter(tmp_path / "b", clock, owner_set={"tpm", "tpd"}, tpm=250_000, tpd=300_000)
    assert lim.plan() == "paid" and lim.tpd == 300_000


def test_panel_allowance_reports_the_plan(tmp_path, clock, monkeypatch):
    from pstviewer import app, config
    path = tmp_path / "ai-ledger.json"
    monkeypatch.setattr(app.manager, "ledger_path", lambda: path)
    monkeypatch.setattr(config, "GROQ_LIMITS_SET", frozenset())
    assert app._allowance()["plan"] == "free"
    Limiter(Ledger(path, config.GROQ_MODEL), clock=__import__("time").time, **FREE).after(
        answer(lambda: __import__("time").time(), tpm=250_000, rpd=500_000))
    al = app._allowance()
    assert al["plan"] == "paid" and al["tokens_left"] is None
    json.dumps(al, allow_nan=False)



# ---- review round: paid detection from Groq's own numbers, the owner's daily cap, the time estimate, the export

def test_owner_caps_below_the_free_plan_do_not_bring_back_the_free_daily_allowance(tmp_path, clock):
    lim = limiter(tmp_path, clock, owner_set={"tpm", "rpd"}, tpm=12_000, rpd=2000)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    assert (lim.tpm, lim.rpd) == (12_000, 2000)              # the owner's caps are kept
    assert lim.plan() == "paid" and lim.tpd is None          # the plan is Groq's, so no free daily allowance
    assert lim.allowance()["daily_cap"] is True              # the owner's request cap is this site's daily limit
    assert lim.allowance()["tokens_left"] is None


def test_owner_settings_tell_the_plan_only_until_groq_states_one(tmp_path, clock):
    lim = limiter(tmp_path, clock, owner_set={"tpm"}, tpm=250_000)
    assert lim.plan() == "paid"
    lim.after(answer(clock, tpm=8000, rpd=1000))             # Groq says free: it is free, whatever was set
    assert lim.plan() == "free" and lim.tpm == 8000 and lim.tpd == 200_000


def test_daily_cap_is_reported(tmp_path, clock):
    lim = limiter(tmp_path, clock, owner_set={"tpd"}, tpd=1_000_000)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    al = lim.allowance()
    assert lim.daily_cap is True and al["daily_cap"] is True and al["tokens_left"] is not None
    free = limiter(tmp_path / "f", clock)
    assert free.daily_cap is False and free.allowance()["daily_cap"] is False


class _JobLim:
    def __init__(self, paid, daily_cap=False):
        self.paid, self.daily_cap = paid, daily_cap

    def plan(self):
        return "paid" if self.paid else "free"


def _job(limiter_):
    job = askjob._Job.__new__(askjob._Job)
    job.limiter = limiter_
    return job


@pytest.mark.parametrize("lim, source, cause", [
    (_JobLim(False), "ledger", "free"), (_JobLim(False), "groq", "free"),
    (_JobLim(True, daily_cap=True), "ledger", "cap"), (_JobLim(True, daily_cap=True), "groq", "service"),
    (_JobLim(True, daily_cap=True), "headers", "service"), (_JobLim(True), "ledger", "service"),
    (None, "ledger", "free")])
def test_quota_cause(lim, source, cause):
    assert _job(lim).quota_cause(source) == cause


def test_export_words_follow_the_state():
    from pstviewer import askexport
    assert askexport._paused_why({"why": "quota", "cause": "cap"}) == "paused: this site's daily limit on AI use is reached"
    assert askexport._paused_why({"why": "quota", "cause": "service"}).startswith("paused: the AI service's daily")
    assert "free" in askexport._paused_why({"why": "quota", "cause": "free"})
    assert "free" in askexport._paused_why({"why": "quota"})             # an ask paused before this change
    assert askexport._paused_why({"why": "busy"}) == "paused: the AI service is busy"
    assert askexport._plan_words({"plan": "paid"}) == ", paid plan"
    assert askexport._plan_words({"plan": "free"}) == ", free plan"
    assert askexport._plan_words({}) == ""


class _EtaStore:
    def __init__(self, queued, seconds=None):
        self.queued, self.seconds = queued, seconds

    def units(self, status=None):
        return []

    def ranked_counts(self):
        return {"queued": self.queued}

    def get(self, key, default=None):
        return default

    def call_seconds(self, purpose):
        return self.seconds


def _eta_job(tmp_path, clock, *, paid, queued, seconds=None, same_batches=False):
    """same_batches: the free plan's batch sizes kept on a paid plan (as when the site's owner set them)."""
    import dataclasses
    from pstviewer.askstore import JobLimits
    job = askjob._Job.__new__(askjob._Job)
    limits = JobLimits.from_config()
    if same_batches:
        limits = dataclasses.replace(limits, batch_set=frozenset(askjob.PAID_BATCH))
    job.store, job.limits, job.provider = _EtaStore(queued, seconds), limits, None
    job.limiter = limiter(tmp_path, clock)
    if paid:
        job.limiter.after(answer(clock, tpm=250_000, rpd=500_000))
    return job


def test_paid_time_estimate_counts_each_call(tmp_path, clock):
    free = _eta_job(tmp_path / "f", clock, paid=False, queued=400)
    paid = _eta_job(tmp_path / "p", clock, paid=True, queued=400)
    free_s, paid_s = free.eta()[0], paid.eta()[0]
    calls = round(free_s / 60)                                # free plan: one call a minute
    assert calls >= 100
    assert paid_s < free_s                                    # the paid plan is faster...
    at_once = paid.parallel()                                 # calls sent at once on a paid plan
    assert at_once == max(1, config.AI_CONCURRENCY)
    same = _eta_job(tmp_path / "q", clock, paid=True, queued=400, same_batches=True)
    same_s = same.eta()[0]
    assert same_s >= calls * askjob.CALL_SECONDS / at_once - 1   # ...but each call still takes its time
    assert paid_s < same_s                                    # bigger batches: fewer calls, sooner done
    slow = _eta_job(tmp_path / "s", clock, paid=True, queued=400, seconds=10.0, same_batches=True)
    assert slow.eta()[0] >= calls * 10 / at_once - 1          # this ask's own measured call time wins


def test_store_call_seconds(tmp_path):
    from pstviewer.askstore import AskStore
    st = AskStore(tmp_path / "a", create=True)
    try:
        assert st.call_seconds("extract") is None
        for ms in (2000, 3000, 4000):
            st.add_usage("extract", "m", Usage(prompt=1, completion=1), ms, "ok", 1)
        st.add_usage("extract", "m", Usage(), 60_000, "truncated", 1)   # not an answered call
        st.add_usage("plan", "m", Usage(), 900, "ok", 1)
        assert st.call_seconds("extract") == pytest.approx(3.0)
    finally:
        st.close()


# ---- recheck round: the owner's request cap, other models' free limits, unreadable settings

def test_owner_request_cap_on_the_paid_plan_is_the_sites_own_daily_limit(tmp_path, clock):
    lim = limiter(tmp_path, clock, owner_set={"rpd"}, rpd=20)
    lim.after(answer(clock, tpm=250_000, rpd=500_000))
    assert lim.plan() == "paid" and lim.rpd == 20 and lim.tpd is None
    assert lim.daily_cap is True and lim.allowance()["daily_cap"] is True
    for _ in range(25):
        lim._count(clock(), prompt=10, cached=0, completion=10)
    lim.ledger.set_probe(clock())
    with pytest.raises(QuotaExhausted) as e:
        lim.before(100)
    assert e.value.source == "ledger"
    job = askjob._Job.__new__(askjob._Job)
    job.limiter = lim
    assert job.quota_cause(e.value.source) == "cap"
    # A request cap at or above Groq's own is not the site's limit: Groq's is the one in force.
    high = limiter(tmp_path / "h", clock, owner_set={"rpd"}, rpd=900_000)
    high.after(answer(clock, tpm=250_000, rpd=500_000))
    assert high.daily_cap is False


@pytest.mark.parametrize("tpm, rpd", [(30_000, 1000), (6000, 14_400), (8000, 1000)])
def test_free_models_with_one_high_limit_stay_free(tmp_path, clock, tpm, rpd):
    lim = limiter(tmp_path, clock)
    lim.after(answer(clock, tpm=tpm, rpd=rpd))
    assert lim.plan() == "free" and lim.tpd == 200_000


@pytest.mark.parametrize("raw, counted", [("250000", True), (" 2000 ", True), ("1,000,000", False), ("abc", False),
                                          ("0", False), ("-5", False), ("", False)])
def test_only_readable_owner_settings_are_caps(monkeypatch, raw, counted):
    from pstviewer import config
    monkeypatch.setenv("PSTV_GROQ_TOKENS_PER_DAY", raw)
    assert config._positive_set("PSTV_GROQ_TOKENS_PER_DAY") is counted


@pytest.mark.parametrize("env, value, want", [
    ("PSTV_GROQ_TOKENS_PER_DAY", "0", ("GROQ_TOKENS_PER_DAY", 200_000)),
    ("PSTV_GROQ_TOKENS_PER_DAY", "-5", ("GROQ_TOKENS_PER_DAY", 200_000)),
    ("PSTV_GROQ_TOKENS_PER_DAY", "1,000,000", ("GROQ_TOKENS_PER_DAY", 200_000)),
    ("PSTV_GROQ_TOKENS_PER_DAY", "1000000", ("GROQ_TOKENS_PER_DAY", 1_000_000)),
    ("PSTV_GROQ_TOKENS_PER_MINUTE", "-1", ("GROQ_TOKENS_PER_MINUTE", 8000)),
    ("PSTV_GROQ_TOKENS_PER_MINUTE", "250000", ("GROQ_TOKENS_PER_MINUTE", 250_000)),
    ("PSTV_GROQ_REQUESTS_PER_DAY", "0", ("GROQ_REQUESTS_PER_DAY", 1000)),
])
def test_ignored_settings_really_are_ignored(env, value, want):
    # config reads the environment once, at import: check in a fresh interpreter.
    import subprocess
    import sys
    from pathlib import Path
    code = f"from pstviewer import config; print(config.{want[0]})"
    out = subprocess.run([sys.executable, "-c", code], env={"PATH": "/usr/bin:/bin", env: value},
                         cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert int(out.stdout.strip()) == want[1]
