"""A hard spending limit around a provider: a request that could pass the limit is never sent, a failed one is counted at the most it
can have cost, and every request goes into a ledger file, so runs one after another share one limit (only_run: never two at once, as the
money a request may still cost is known only to the process that sent it).

Any provider with chat(ChatRequest) -> ChatResult fits (pstviewer.llm.Provider), so another service or model is measured by the same
runner: give its prices. Prices are per million tokens."""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from pstviewer.aitypes import QuotaExhausted


@dataclass(frozen=True)
class Price:
    fresh: float                # input tokens not in the cache
    cached: float
    out: float                  # the answer and the hidden reasoning

    def of(self, prompt: int, cached: int, completion: int) -> float:
        return ((prompt - cached) * self.fresh + cached * self.cached + completion * self.out) / 1e6


GPT_OSS_120B_GROQ = Price(0.33, 0.17, 0.71)         # console.groq.com/docs/models, read 2026-12-24


@dataclass
class Purse:
    """What may be spent, over every run that names the same ledger."""
    ledger: Path
    limit: float                # for this label's group, all runs together
    group: str
    lock: threading.Condition = field(default_factory=lambda: threading.Condition(threading.RLock()))
    held: float = 0.0           # the most the requests out now can cost

    def spent(self) -> float:
        if not self.ledger.exists():
            return 0.0
        return sum(r["usd"] for r in map(json.loads, filter(None, self.ledger.read_text().splitlines())) if r.get("group") == self.group)

    def write(self, row: dict) -> None:
        with self.ledger.open("a") as f:
            f.write(json.dumps({"group": self.group, **row}) + "\n")


def only_run(ledger: Path):
    """Held while a run spends from this ledger; a second one is refused. Keep what it returns until the run ends."""
    ledger.parent.mkdir(parents=True, exist_ok=True)
    f = open(ledger.with_name(ledger.name + ".lock"), "a")       # noqa: SIM115 - open for the whole run
    try:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        pass
    except OSError:
        f.close()
        raise SystemExit(f"another run (this is process {os.getpid()}) is spending from {ledger}: one at a time") from None
    return f


# an answer that came back broken was written, and one that nobody waited for may have been
_MAY_HAVE_COST = {"truncated", "bad_output", "unavailable"}


class Metered:
    """The provider one question uses. each: once it has cost this much it sends no more (its last request may pass it). Only the
    purse's limit is held before a request at the most it can cost: held for each too, 8,000 answer tokens that are almost never
    written stopped nine questions at 60% of what they were allowed."""

    def __init__(self, provider, price: Price, purse: Purse, label: str, each: float = 1.0, keep_refused: bool = False):
        self.p, self.price, self.purse, self.label, self.each = provider, price, purse, label, each
        self.keep_refused = keep_refused    # a made-up mailbox only: what a refused reply said, so its cause can be read later
        self.name, self.model = provider.name, provider.model
        self.spent, self.n, self.failed = 0.0, 0, 0
        self.tokens = {"prompt": 0, "cached": 0, "completion": 0}
        self.biggest = 0
        self.spans: list[tuple[float, float]] = []      # when each request was out, for the time the service itself took
        self.stopped = False                # a request was held back by the limit: the question was cut, no fault of the app's

    def chat(self, req):
        size = len(req.system or "") + max(len(req.user or ""), len(json.dumps(req.turns or (), default=str))) + len(json.dumps(req.schema or {})) + len(json.dumps(req.tools or ()))
        worst = self.price.of(int(size / 2.0), 0, int(req.max_output_tokens or 0))      # tables of numbers take a token for about two characters
        with self.purse.lock:
            # money only held by requests that are out comes back, most of it: wait for it, a question is cut only when it is spent
            while self.spent < self.each and self.purse.spent() + worst <= self.purse.limit < self.purse.spent() + self.purse.held + worst:
                self.purse.lock.wait(5)
            if self.purse.spent() + self.purse.held + worst > self.purse.limit or self.spent >= self.each:
                self.stopped = True
                raise QuotaExhausted("the evaluation's spending limit is reached")
            self.purse.held += worst
        t0 = time.time()
        try:
            try:
                r = self.p.chat(req)
            finally:
                self.spans.append((t0, time.time()))
        except Exception as e:
            u = getattr(e, "usage", None)
            sure = u is not None and (u.prompt or u.completion)
            # refused before it ran (busy, no such key) costs nothing; an answer that came back broken, or not in time, may have cost all of it
            ran = getattr(e, "code", "") in _MAY_HAVE_COST and getattr(e, "http_status", None) not in (429, 498, 503)
            cost = self.price.of(u.prompt, u.cached, u.completion) if sure else worst if ran else 0.0
            with self.purse.lock:
                self.purse.held -= worst
                self.purse.lock.notify_all()
                self.failed += 1
                self.spent += cost
                self.purse.write({"label": self.label, "schema": req.schema_name, "failed": getattr(e, "code", type(e).__name__), "sure": bool(sure), "usd": round(cost, 6),
                                  **({"why": getattr(e, "error_code", ""), "said": getattr(e, "failed_text", "")[:2000]} if self.keep_refused else {})})
            raise
        u = r.usage
        cost = self.price.of(u.prompt, u.cached, u.completion)
        with self.purse.lock:
            self.purse.held -= worst
            self.purse.lock.notify_all()
            self.spent += cost
            self.n += 1
            self.biggest = max(self.biggest, u.prompt)
            for k in self.tokens:
                self.tokens[k] += getattr(u, k)
            self.purse.write({"label": self.label, "schema": req.schema_name, "prompt": u.prompt, "cached": u.cached, "completion": u.completion,
                              "usd": round(cost, 6), "ms": int((time.time() - t0) * 1000),
                              **({"said": str(r.data)[:2000]} if self.keep_refused and req.schema_name == "check" else {})})
        return r

    __call__ = chat

    @property
    def send_turns(self):
        return self.p.send_turns

    @send_turns.setter
    def send_turns(self, v):
        self.p.send_turns = v

    @property
    def send_unchecked_calls(self):
        return self.p.send_unchecked_calls

    @send_unchecked_calls.setter
    def send_unchecked_calls(self, v):
        self.p.send_unchecked_calls = v
