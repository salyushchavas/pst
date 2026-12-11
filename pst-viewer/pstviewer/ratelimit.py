"""Keeping Ask inside the AI service's free limits: a per-minute token window and a rolling 24-hour ledger.

The ledger is a small JSON file next to the work folder that lists, per model, the time and token count of each
AI request in the last 24 hours. It holds counts only, never text. Groq's daily limits refill continuously, so
nothing here waits for a daily reset: the ask resumes when old requests age out of the 24-hour window, or when
Groq's own "try again in" time says so.

Every count is prompt - cached + completion: cached prompt tokens do not count toward Groq's limits.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from .aitypes import ChatResult, QuotaExhausted, RateHeaders, RateLimited, RequestTooLarge

log = logging.getLogger("pstviewer.ask")

try:
    import fcntl
except ImportError:          # Windows
    fcntl = None             # type: ignore[assignment]
try:
    import msvcrt
except ImportError:          # everything but Windows
    msvcrt = None            # type: ignore[assignment]

DAY = 24 * 3600.0
MINUTE = 60.0
MINUTE_SHARE = 0.9          # use at most this share of the per-minute tokens
DAY_SHARE = 0.97            # soft daily limit: this share of the daily tokens
PROBE_SECONDS = 600.0       # when the ledger says the day is used up, let one request through this often
HEADER_GRACE = 30.0         # added to Groq's request reset time
UNKNOWN_WAIT = 600.0        # a daily limit with no stated wait
NOMINAL_REQUEST = 4000      # a typical request, for the allowance shown in the panel

CPT_DEFAULT = 3.2           # characters per token, before any calibration
CPT_MIN, CPT_MAX = 2.5, 4.5
CPT_ALPHA = 0.2


@contextmanager
def _locked(lock_path: Path) -> Iterator[None]:
    """An exclusive lock between processes (fcntl, or msvcrt on Windows; none elsewhere)."""
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        elif msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


class Ledger:
    """Per-model counts of the AI requests of the last 24 hours, shared by every process through one file.

    File: {"v": 2, "models": {model: {"entries": [[t, requests, tokens], ...], "cpt": 3.2, "probe_at": t|null}}}"""

    def __init__(self, path: Path, model: str):
        self.path = Path(path)
        self.model = model
        self._lock_path = self.path.with_name(self.path.name + ".lock")

    # ---- file access
    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or data.get("v") != 2 or not isinstance(data.get("models"), dict):
            data = {"v": 2, "models": {}}
        return data

    def _model(self, data: dict) -> dict:
        entry = data["models"].get(self.model)
        if not isinstance(entry, dict):
            entry = data["models"][self.model] = {}
        if not isinstance(entry.get("entries"), list):
            entry["entries"] = []
        entry.setdefault("cpt", CPT_DEFAULT)
        entry.setdefault("probe_at", None)
        return entry

    def _write(self, data: dict) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, self.path)

    @contextmanager
    def _update(self) -> Iterator[dict]:
        """Read, change and write the model's entry under the lock. Old entries are dropped on every write."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _locked(self._lock_path):
            data = self._read()
            entry = self._model(data)
            yield entry
            _prune(data)
            self._write(data)

    def _entries(self, since: float) -> list[list]:
        entries = self._model(self._read())["entries"]
        return sorted((e for e in entries if _entry_ok(e) and e[0] > since), key=lambda e: e[0])

    # ---- public
    def record(self, *, prompt: int, cached: int, completion: int, requests: int = 1, t: float | None = None) -> None:
        tokens = max(0, int(prompt) - int(cached)) + max(0, int(completion))
        when = time.time() if t is None else float(t)
        with self._update() as entry:
            entry["entries"].append([round(when, 3), int(requests), tokens])

    def window(self, now: float) -> dict:
        entries = self._entries(now - DAY)
        return {"requests": sum(e[1] for e in entries), "tokens": sum(e[2] for e in entries)}

    def recent(self, now: float, seconds: float = MINUTE) -> list[tuple[float, int]]:
        """(time, tokens) of the requests of the last `seconds`, oldest first."""
        return [(float(e[0]), int(e[2])) for e in self._entries(now - seconds)]

    def age_out_at(self, now: float, *, need_tokens: int, tpd: int, rpd: int) -> float:
        """The earliest time at which the 24-hour window has room for one more request of need_tokens."""
        entries = self._entries(now - DAY)
        token_room = DAY_SHARE * tpd
        need = min(max(0, need_tokens), token_room)
        requests = sum(e[1] for e in entries)
        tokens = sum(e[2] for e in entries)
        at = now
        for t, n, tok in entries:
            if requests < rpd - 1 and tokens + need <= token_room:
                break
            requests -= n
            tokens -= tok
            at = t + DAY + 1.0
        return max(now, at)

    def chars_per_token(self) -> float:
        try:
            cpt = float(self._model(self._read()).get("cpt") or CPT_DEFAULT)
        except (TypeError, ValueError):
            cpt = CPT_DEFAULT
        return min(CPT_MAX, max(CPT_MIN, cpt))

    def calibrate(self, chars: int, prompt_tokens: int) -> None:
        if chars <= 0 or prompt_tokens <= 0:
            return
        sample = min(CPT_MAX, max(CPT_MIN, chars / prompt_tokens))
        with self._update() as entry:
            try:
                old = float(entry.get("cpt") or CPT_DEFAULT)
            except (TypeError, ValueError):
                old = CPT_DEFAULT
            entry["cpt"] = round(min(CPT_MAX, max(CPT_MIN, (1 - CPT_ALPHA) * old + CPT_ALPHA * sample)), 4)

    def probe_at(self) -> float | None:
        value = self._model(self._read()).get("probe_at")
        return float(value) if isinstance(value, (int, float)) else None

    def set_probe(self, t: float) -> None:
        with self._update() as entry:
            entry["probe_at"] = float(t)


def _entry_ok(e) -> bool:
    return (isinstance(e, list) and len(e) == 3 and all(isinstance(x, (int, float)) for x in e)
            and math.isfinite(e[0]))


def _prune(data: dict) -> None:
    """Drop entries more than 24 hours older than the newest one. Measured from the newest entry rather than
    the wall clock, so a test's fake clock and the real one both work."""
    models = [m for m in data["models"].values() if isinstance(m, dict) and isinstance(m.get("entries"), list)]
    for m in models:
        m["entries"] = [e for e in m["entries"] if _entry_ok(e)]
    newest = max((e[0] for m in models for e in m["entries"]), default=None)
    if newest is not None:
        for m in models:
            m["entries"] = [e for e in m["entries"] if e[0] > newest - DAY]


def _quietly(fn: Callable, *args, **kwargs) -> None:
    """Ledger writes never stop an ask: the ledger is a soft limit, and Groq's own 429 still protects."""
    try:
        fn(*args, **kwargs)
    except OSError as e:
        log.warning("ai ledger write failed (%s)", type(e).__name__)


class Limiter:
    """Decides, before each AI request, whether to send it now, wait a little, or pause the ask.

    before() returns seconds to wait (the per-minute limit) or raises QuotaExhausted (the day's allowance) or
    RequestTooLarge. after() records what a request cost. `sleep` is what llm.call waits with, so tests can
    pass a fake clock and a fake sleep together."""

    def __init__(self, ledger: Ledger, *, tpm: int, rpd: int, tpd: int, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, probe_per_task: bool = False):
        self.ledger = ledger
        self.tpm, self.rpd, self.tpd = int(tpm), int(rpd), int(tpd)
        self.clock = clock
        self.sleep = sleep
        self._headers: RateHeaders | None = None
        # The day's probe was given to the request in flight: its retries (a busy service, a stray error) go on
        # under it instead of pausing the ask for PROBE_SECONDS before the service ever answered.
        self._holds_probe = False
        # With probe_per_task the probe lasts for the caller's whole task (askjob calls release_probe when it
        # ends), so the task's own resends (a cut-off answer, a bad one) go under it too: the task ends in one
        # probe instead of pausing PROBE_SECONDS before each resend.
        self.probe_per_task = bool(probe_per_task)
        # Requests of the last minute by an earlier round still count at the service.
        self._minute: deque[tuple[float, int]] = deque(ledger.recent(clock()))

    # ---- checks before a request
    def before(self, est_tokens: int) -> float:
        now = self.clock()
        if est_tokens > self.tpm:
            raise RequestTooLarge("This request is larger than the AI service allows in one minute.")
        self._check_headers(now)
        probe = self._check_day(now, est_tokens)
        wait = self._minute_wait(now, est_tokens)
        if probe and wait == 0 and not self._holds_probe:
            # The ledger says the day is used up, but let this one through: Groq's own answer is what counts.
            _quietly(self.ledger.set_probe, now)
            self._holds_probe = True
        return wait

    def request_over(self) -> None:
        """The request holding the day's probe is over (answered or given up): the next one waits its turn,
        unless the probe lasts for the whole task (probe_per_task)."""
        if not self.probe_per_task:
            self._holds_probe = False

    def release_probe(self) -> None:
        """The task holding the day's probe is over: the next one waits its turn."""
        self._holds_probe = False

    def _check_headers(self, now: float) -> None:
        h = self._headers
        if h is None or h.remaining_requests is None or h.remaining_requests > 1:
            return
        resume_at = h.at + (h.reset_requests_s if h.reset_requests_s is not None else UNKNOWN_WAIT) + HEADER_GRACE
        if resume_at > now:
            raise QuotaExhausted(resume_at=resume_at, source="headers")

    def _check_day(self, now: float, est: int) -> bool:
        """The rolling 24-hour soft limit. True when this request may go only as the probe of the last
        PROBE_SECONDS; raises QuotaExhausted when that probe was already used."""
        used = self.ledger.window(now)
        if used["requests"] < self.rpd - 1 and used["tokens"] + est <= DAY_SHARE * self.tpd:
            return False
        probe = self.ledger.probe_at()
        if probe is None or now - probe >= PROBE_SECONDS or self._holds_probe:
            return True
        resume_at = min(self.ledger.age_out_at(now, need_tokens=est, tpd=self.tpd, rpd=self.rpd),
                        probe + PROBE_SECONDS)
        raise QuotaExhausted(resume_at=max(resume_at, now + 1.0), source="ledger")

    def _minute_wait(self, now: float, est: int) -> float:
        while self._minute and self._minute[0][0] <= now - MINUTE:
            self._minute.popleft()
        wait = 0.0
        budget = MINUTE_SHARE * self.tpm
        used = sum(tok for _, tok in self._minute)
        if self._minute and used + est > budget:
            to_free = used + est - budget
            freed = 0
            for t, tok in self._minute:
                freed += tok
                wait = t + MINUTE - now
                if freed >= to_free:
                    break
        h = self._headers
        if (h is not None and h.at > now - MINUTE and h.remaining_tokens is not None
                and h.remaining_tokens < est):
            reset = min(MINUTE, h.reset_tokens_s if h.reset_tokens_s is not None else MINUTE)
            wait = max(wait, h.at + reset - now)
        return max(0.0, wait)

    # ---- bookkeeping after a request
    def after(self, result: ChatResult, *, chars: int = 0) -> None:
        """A request answered: count its tokens (minute window and ledger), keep its rate headers, and
        calibrate the characters-per-token estimate when `chars` (the request's text length) is given."""
        now = self.clock()
        self.request_over()
        if result.headers is not None and result.headers.present():
            self._headers = result.headers
        u = result.usage
        self._count(now, prompt=u.prompt, cached=u.cached, completion=u.completion)
        if chars > 0 and u.prompt > 0:
            _quietly(self.ledger.calibrate, chars, u.prompt)

    def spent(self, *, prompt: int = 0, cached: int = 0, completion: int = 0) -> None:
        """A request that cost tokens but gave no usable answer (cut off, or output the service rejected)."""
        self._count(self.clock(), prompt=prompt, cached=cached, completion=completion)

    def _count(self, now: float, *, prompt: int, cached: int, completion: int) -> None:
        tokens = max(0, prompt - cached) + max(0, completion)
        self._minute.append((now, tokens))
        _quietly(self.ledger.record, prompt=prompt, cached=cached, completion=completion, t=now)

    def on_rate_limited(self, err: RateLimited) -> float:
        """Seconds to wait for a per-minute limit; raises QuotaExhausted for a daily one."""
        now = self.clock()
        if err.headers is not None and err.headers.present():
            self._headers = err.headers
        retry = err.retry_s
        if retry is None and err.headers is not None:
            retry = err.headers.retry_after_s
        if err.day_signal or (retry is not None and retry > 120):
            raise QuotaExhausted(resume_at=now + (retry if retry is not None else UNKNOWN_WAIT), source="groq")
        if retry is None:
            h = err.headers
            retry = min(MINUTE, h.reset_tokens_s) if h is not None and h.reset_tokens_s is not None else 10.0
        return retry + 1.0

    def allowance(self) -> dict:
        """{"requests_left", "tokens_left", "resume_at"} for the panel; resume_at is None unless paused."""
        now = self.clock()
        used = self.ledger.window(now)
        requests_left = max(0, self.rpd - used["requests"])
        tokens_left = max(0, int(self.tpd - used["tokens"]))
        h = self._headers
        if h is not None and h.remaining_requests is not None and h.at > now - DAY:
            requests_left = min(requests_left, h.remaining_requests)
        resume_at = None
        try:
            self._check_headers(now)
            if used["requests"] >= self.rpd - 1 or used["tokens"] + NOMINAL_REQUEST > DAY_SHARE * self.tpd:
                resume_at = self.ledger.age_out_at(now, need_tokens=NOMINAL_REQUEST, tpd=self.tpd, rpd=self.rpd)
        except QuotaExhausted as e:
            resume_at = e.resume_at
        return {"requests_left": requests_left, "tokens_left": tokens_left, "resume_at": resume_at}
