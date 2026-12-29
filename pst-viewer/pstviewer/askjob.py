"""The Ask pipeline. run() is what the ask child process does; run_static() builds an answer that needs no AI
("Everyone in this mailbox", a list of emails) in whatever thread or process holds the ask (spec 3.4).

run() is idempotent and resumable: each step is skipped when its result is already stored, so a paused,
yielded or crashed ask continues where it stopped. The steps: plan, person timeline, search funnel, then
waves of units and the task loop (extract, refine, ops, replan, read_more). Progress goes to state.json and
events.jsonl as counts and plain labels built here; no email or attachment text goes into either, and the
log gets only state names, counts and codes.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
from concurrent.futures import Future
from datetime import date
from pathlib import Path
from typing import Callable

from . import (askagent, askbrief, askchat, askplan, askread, askrules, askwork, config, files, funnel, indexdb, llm, mails, people,
               prompts, refine, search, skills, table, textutil, units, verify, workspace)
from .aitypes import (AuthFailed, BadOutput, ChatRequest, ChatResult, OutputTruncated, ProviderUnavailable,
                      QuotaExhausted, Refused, RequestTooLarge, SpendLimit, Stopped, TlsFailed)
from .askstore import AskStore, JobLimits, Plan, Row, Task, Unit
from .mask import Masker
from .ratelimit import MINUTE_SHARE, Ledger, Limiter, holder_key

__all__ = ["EXIT_DONE", "EXIT_PAUSED", "EXIT_DEADLINE", "EXIT_YIELD", "JobLimits", "run", "run_directory",
           "run_static"]

EXIT_DONE, EXIT_PAUSED, EXIT_DEADLINE, EXIT_YIELD = 0, 10, 11, 12

log = logging.getLogger("pstviewer.ask")

# Labels (spec 7.3). {time} and {d} in paused labels are filled by the panel from resume_at: {time} in the
# person's local time, {d} counting down while the panel is open.
LABEL_PLANNING = "Understanding your question…"
LABEL_SEARCHING = "Searching…"
LABEL_YIELD = "Taking turns: another question is being read. Yours continues in a few minutes."
LABEL_PAUSED_QUOTA = ("Paused: the free AI allowance is used up for now. Continues by itself at {time} (in {d}). "
                      "Keep this tab open; results so far are below.")
LABEL_PAUSED_LIMIT = ("Paused: the AI service's daily limit is used up for now. Continues by itself at {time} (in {d}). "
                      "Keep this tab open; results so far are below.")
LABEL_PAUSED_CAP = ("Paused: this site's daily limit on AI use is reached. Continues by itself at {time} (in {d}). "
                    "Keep this tab open; results so far are below.")
LABEL_PAUSED_BUSY = "The AI service is busy; trying again at {time}."
LABEL_PAUSED_OFFLINE = "This computer cannot reach the internet. Your question goes on by itself when it can: next try at {time}."
OFFLINE_PAUSE = 30                  # seconds until the next try
LABEL_SPEND = ("No question can be answered now: the AI account has reached its spending limit. Whoever runs this site can raise it "
               "on the AI service's billing page; then ask again.")
LABEL_AUTH = "Ask is switched off: the AI service refused this site's key. Tell whoever runs this site."
LABEL_TLS = "Ask cannot check the AI service's certificate from this computer. Tell whoever runs this site."
LABEL_INTERNAL = "Something went wrong while answering. Your partial results are kept."
LABEL_AI_OFF = "Ask is switched off on this server."
LABEL_NARROWING = "Narrowing the list…"
NOTE_NOT_NARROWED = "Everyone is listed: the list could not be narrowed the way the question asks."
# The same fact in a file of the list, true also after later changes ("only people from bluepeak")
FILE_NOT_NARROWED = ("The list could not be narrowed the way the question asks, so it started from everyone in "
                     "this mailbox.")
NOTE_NARROWED_IN_PART = "The list was narrowed only in part: some of what the question asks could not be done."
KEEP_OPEN_BELOW = " Keep this tab open; results so far are below."
# Why a typed change to a finished list was not made, when the AI may take it later ("Type it again later.")
NOW_QUOTA = {"free": "The free AI allowance is used up for now.",
             "cap": "This site's daily limit on AI use is reached for now.",
             "service": "The AI service's daily limit is used up for now."}
NOW_BUSY = "The AI service is busy."
NOW_OFFLINE = "This computer cannot reach the internet."
NOW_INTERNAL = "Something went wrong."
AGAIN_LATER = "Type it again later."
AGAIN_SOON = "Type it again in a few minutes."
LABEL_UNSUPPORTED = "Not answered: Ask answers only from the emails in this mailbox."
LABEL_ANSWERING = "Reading the conversations that match best…"
ANSWER_CONVS = 12             # conversations a written answer may read (as many as fit in one request)
# In depth reads every part of every conversation, round after round: the parts that do not fit a round wait (unread)
# for the next one, and a part the AI service gave no answer for is sent again, up to MAX_PART_TRIES times. After
# DEEP_FAILED_ROUNDS rounds in a row with no answer the reading stops and says what is left ("read more" goes on).
MAX_PART_TRIES = 3
DEEP_FAILED_ROUNDS = 2
DEEP_TRIES = "deep_tries"     # meta key: {unit_id: times the part was sent and the AI service gave no answer}
DEEP_MIN_BUDGET = 600         # a round's emails, in tokens, however long the answer so far (one part always goes)
ANSWER_PAID_REQUEST = 16_000  # one answer request's tokens on a paid plan (the free plan's request size otherwise)
# Reading batches on a paid plan. The free plan's sizes keep each request under its 8,000 tokens a minute, so
# every few emails repeat the whole instructions (about 1,300 tokens). A paid plan allows far bigger requests:
# the same emails go in about a third as many requests, and the instructions are sent that much less often.
# A size the site's owner set (JobLimits.batch_set) stays as set.
PAID_BATCH = {"units_per_call": 8, "data_tokens": 7000, "max_request_tokens": 16_000, "max_output_tokens": 4000}
# What a request holds besides its emails (instructions, JOB lines, schema: about 1,520 tokens), with room to spare,
# and how much larger email text can come out when the request is counted (at 3.2 characters a token) than when
# its units were cut (at the ledger's learned rate, up to 4.5): every grown batch still fits its request.
PAID_RESERVE = 1800
PAID_CPT_MARGIN = 1.4
NO_ANSWER = "The AI service could not answer from these emails. Ask again, or say it another way."
# The lookup ran (it searched or read) and ended with no answer written: the service did answer, with calls
NO_ANSWER_LOOKED = ("The AI looked through the emails but did not write an answer from them. Ask again, or say it "
                    "another way.")
LABEL_NO_ANSWER_LOOKED = "Not answered: the AI looked through the emails but wrote no answer."
# An answer the check left wholly out: every value in it was missing from the emails the AI was shown
NOT_CONFIRMED = "The details could not be confirmed from the emails, so none is shown."
LABEL_BRIEF = "Waiting for your yes."
LABEL_NOT_CONFIRMED = "Not confirmed: the details could not be confirmed from the emails."
LABEL_AGENT_PARTIAL = "Not answered yet: the answer was not written."
WHY_STOPPED = "Stopped by you."
WHY_DEADLINE = "This mailbox session is ending."
WHY_QUOTA = "The free AI allowance will not return before this file is deleted."
WHY_LIMIT = "The AI service's daily limit will not allow more before this file is deleted."
WHY_CAP = "This site's daily limit on AI use will not allow more before this file is deleted."
# A busy service after the request's own retries (llm.BACKOFF): the ask pauses this long, longer each time in a
# row (the count is kept in the ask, so it grows across rounds), and the next answered request starts it again.
# Pauses for a daily or per-minute limit keep the time the service gives.
BUSY_PAUSES = (60, 120, 300)
WAIT_MINUTE = "Waiting {s} s for the per-minute limit"
WAIT_BUSY = "The AI service is busy; trying again in {s} s"
WAIT_OFFLINE = "This computer cannot reach the internet; trying again in {s} s"
LABEL_NO_INDEX = "Could not prepare this mailbox for questions: its search data is missing."
MAY_PAUSE = " · may pause when the free allowance runs out"
MAY_PAUSE_CAP = " · may pause at this site's daily limit on AI use"

# Sizes for the time estimate, measured in live gpt-oss-120b asks (2026-12-11): the fixed part of an EXTRACT
# request (system, schema, job) and the reasoning of each call, in tokens; the answer per email is
# askread.answer_rate. A typical unit (tokens, emails) stands in for conversations not yet cut into units.
CALL_OVERHEAD = 1250
CALL_REASONING = 330
CALL_ANSWER = 450             # the rows one reading call writes, on average
ESTIMATE_SAMPLE = 24          # conversations cut into units to estimate a read's size (the rest are scaled)
PAID_TOKENS_PER_MINUTE = 130_000
AHEAD_MARGIN = 90           # seconds before the deadline when no more calls are sent ahead   # measured on Groq's Dev tier, one call at a time
TYPICAL_UNIT = 900
TYPICAL_EMAILS = 4
# Seconds one reading call takes, for the time estimate until this ask has its own (measured live on
# gpt-oss-120b, 2026-12-11: median 2.7 s, 90% within 4 s). Calls go one after another, so on a paid plan, where
# the per-minute tokens no longer set the pace, this does.
CALL_SECONDS = 4.0
REFUSED_NOTE = "the AI service refused this request"
SAFETY_MARGIN_S = 60
# A Moderate read of this many conversations or more (a table of every matching conversation), or of more than
# BIG_READ_MIN estimated to cost more than config.AI_CONFIRM_COST, shows what it will send and cost first and
# starts when Start reading is pressed, as In depth does (confirm_step). Smaller reads are never estimated.
BIG_READ_CONVS = 150
BIG_READ_MIN = 40
# The free plan has a day of tokens, shared by everyone on the site (each browser at most config.ASK_USER_SHARE of
# it): a read of a few dozen conversations can use it all. There a Moderate read waits for Start too when its
# estimate is more than this browser can still spend today, or more than FREE_READ_DAY_SHARE of what is left of
# the day: it would stop partway and lock the person out until tomorrow. Smaller reads start at once.
FREE_READ_DAY_SHARE = 0.4
FREE_ESTIMATE_MIN = 5           # free plan: fewer conversations than this start at once, unestimated
# the Start card and its chat line when a read needs more than this browser's share has left today (a fact, no advice)
OVER_SHARE = "That is more than your share has left today: the reading would stop part-way."
SHARE_MARGIN = 1.25             # the estimate scales a sample: a read near the limit is read as over it


class _Exit(Exception):
    """Ends the round with an exit code (the state is already written)."""

    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


class _Fail(Exception):
    """Ends the ask as failed with an error code and a label for staff."""

    def __init__(self, code: str, label: str):
        super().__init__(code)
        self.code = code
        self.label = label


def read_all(convs) -> str:
    """'the 1 matching conversation' or 'all 3 matching conversations' (ask labels and exports share it)."""
    return "the 1 matching conversation" if int(convs or 0) == 1 else f"all {_count(convs, 'matching conversation')}"


def done_label(convs: int, rows: int, review: int) -> str:
    return f"Done: read {read_all(convs)} · {_count(rows, 'row')} · {_needs_review(review)}."


def _n(value) -> str:
    return f"{int(value or 0):,}"


def count(value, one: str, many: str | None = None) -> str:
    """'1 row', '3 rows', '1,200 conversations'."""
    n = int(value or 0)
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


_count = count


def _needs_review(value) -> str:
    return f"{_n(value)} need{'s' if int(value or 0) == 1 else ''} review"


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "less than a minute"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def _tokens(n: int) -> str:
    """1,234,567 tokens as "1.2M", 45,600 as "46K"."""
    return f"{n / 1e6:.1f}M" if n >= 1_000_000 else f"{max(1, round(n / 1000))}K"


def confirm_label(est: dict) -> str:
    """The line a read waiting for Start shows: "Ready to read every conversation: 3,106 conversations (6,258
    emails, 1,995 attachments), about 15M tokens, about $2.40 and 1 h 50 min. Press Start reading." """
    what = "the conversations again for the new column" if est.get("column") else \
        "every conversation" if est.get("deep") else "what the search found"
    cost = est.get("cost") or 0
    money = "under $0.01" if cost < 0.01 else f"${cost:,.2f}"
    day = est.get("day_pct")
    left = int(est.get("share_left_pct") or 0)
    share = (f" That is about {day}% of today's AI allowance" +
             (f" (your share is {est['share_pct']}%)" if est.get("share_pct") else "") +
             (f", about {left}% of what your share has left" if left else "") + "." +
             (f" {OVER_SHARE}" if left > 100 else "")) if day else ""
    return (f"Ready to read {what}: {_count(est.get('convs'), 'conversation')} ({_count(est.get('emails'), 'email')}, "
            f"{_count(est.get('atts'), 'attachment')}), about {_tokens(int(est.get('tokens') or 0))} tokens, about "
            f"{money} and {_duration(60 * int(est.get('minutes') or 1))}.{share} Press Start reading.")


def _tag(ask_dir: Path) -> str:
    """The ask id as it may appear in logs."""
    return hashlib.sha256(ask_dir.name.encode()).hexdigest()[:8]


def _a(noun: str) -> str:
    """The article for a noun ("an interview", "a placement")."""
    return "an" if noun[:1].lower() in "aeiou" else "a"


def _event_noun(events: list[str]) -> str:
    phrase = askplan.events_phrase(events)
    return {"placements": "placement", "submissions": "submission", "interviews": "interview", "offers": "offer",
            "requirements": "requirement", "starts": "start", "accepted offers": "accepted offer"}.get(
        phrase, "matching event")


def _event_nouns(plan) -> tuple[str, str]:
    """The table's rows as a count names them: ("placement", "placements"), else ("row", "rows")."""
    noun = _event_noun(list(getattr(plan, "events", None) or []))
    return ("row", "rows") if noun == "matching event" else (noun, noun + "s")


class _Job:
    def __init__(self, ask_dir: Path, session_dir: Path, *, provider, ledger_path: Path, deadline: float,
                 limits: JobLimits, debug: bool, today: date, clock: Callable[[], float]):
        self.dir = ask_dir
        self.session_dir = session_dir
        self.provider = provider
        self.ledger_path = Path(ledger_path)
        self.deadline = float(deadline)
        self.limits = limits
        self.debug = debug
        self.today = today
        self.clock = clock
        self.tag = _tag(ask_dir)
        self.store = AskStore(ask_dir)
        self.conn = None
        self.limiter: Limiter | None = None
        self.ledger: Ledger | None = None
        self.masker = Masker()
        self.plan: Plan | None = None
        self.who: dict | None = None
        self.mbx_dir: dict | None = None
        self.round = 0
        self.sent: set[str] | None = None
        self.requeued: set[str] = set()
        self.ahead: _Ahead | None = None     # reading calls sent ahead on a paid plan
        self.current: Task | None = None
        self.answered = False         # the service answered the current task this round (a cut-off answer too)
        self.last_state: str | None = None
        self.noted = False
        self.usage0 = 0               # this question's tokens when the round started (read_room)
        self.narrowing = False        # the question's own narrowing of its list is being made
        self.broke: str | None = None  # "auth" or "tls": the AI service refused this server during a list change

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
        self.store.close()

    # ------------------------------------------------------------------ state and events (this child holds them)
    def set_state(self, state: str, label: str, **fields) -> None:
        AskStore.write_state(self.dir, state=state, label=label, **fields)
        if state != self.last_state:
            self.store.event("state", state=state, label=label)
            self.last_state = state
            log.info("ask %s state %s", self.tag, state)

    def partial(self, why: str) -> None:
        cp, rc = self.store.conv_progress(), self.store.ranked_counts()
        # what was left out of the conversations read is told with the answer (left_out), not here: this label
        # ends with why the reading stopped
        label = f"Read {_n(cp['read'])} of {_count(rc['all'], 'matching conversation')}. {why}"
        if self._deep_answer():
            # In depth, answered in words: the parts read of every part kept, and the conversations not cut yet
            label = f"{answer_read_note(self.store)} {why}"
        if self.store.get("agent") and self.store.get("answer") is None:
            # looked up by the AI step by step: no conversations are counted ("Read 0 of 0 …" said nothing true)
            label = f"{LABEL_AGENT_PARTIAL} {why}"
        self.set_state("partial", label, why=None, resume_at=None, note=None, **self.progress())
        self.store.event("partial", label=label)
        self.end_refines(why)

    def end_refines(self, why: str) -> None:
        """Typed changes the AI has not made when a round ends without coming back (failed, stopped, out of
        time): failed, and their chat message says so, instead of "Working on it…" for ever. Typing the change
        again asks for it again."""
        try:
            self.store.end_refines(f"That change was not made. {why}".strip())
        except Exception as e:
            log.info("ask %s could not close its typed changes: %s", self.tag, type(e).__name__)

    def fail(self, code: str, label: str) -> int:
        AskStore.write_state(self.dir, state="failed", label=label, error=code, why=None, resume_at=None, note=None)
        log.info("ask %s failed: %s", self.tag, code)
        self.end_refines(label)
        try:        # ask.db may be what broke; state.json above is what the panel reads
            self.store.event("error", code=code, label=label)
            self.store.event("state", state="failed", label=label)
        except Exception as e:
            log.info("ask %s could not record the failure: %s", self.tag, type(e).__name__)
        return EXIT_DONE

    # ------------------------------------------------------------------ flags and the deadline
    def _flag(self, name: str) -> Path:
        return self.dir / name

    def should_stop(self) -> bool:
        return self._flag("stop.flag").exists() or self.clock() >= self.deadline

    def checkpoint(self) -> None:
        """Between steps and before each task: Stop, the session deadline, then taking turns."""
        if self._flag("stop.flag").exists():
            self.store.hold_pending(("extract",))
            self.store.put("stopped", True)
            self._flag("stop.flag").unlink(missing_ok=True)
            self.partial(WHY_STOPPED)
            raise _Exit(EXIT_DONE)
        if self.clock() >= self.deadline:
            self.partial(WHY_DEADLINE)
            raise _Exit(EXIT_DEADLINE)
        if self._flag("yield.flag").exists():
            self._flag("yield.flag").unlink(missing_ok=True)
            self.set_state("queued", LABEL_YIELD, why="yield", note=None)
            self.store.event("queued", ahead=1, label=LABEL_YIELD)
            raise _Exit(EXIT_YIELD)

    # ------------------------------------------------------------------ the AI call (usage recorded here only)
    def call(self, req: ChatRequest) -> ChatResult:
        if self.provider is None:
            raise _Fail("ai_off", LABEL_AI_OFF)
        model = getattr(self.provider, "model", "") or ""
        started = time.monotonic()
        sent = self.ahead.take(req) if self.ahead is not None else None
        try:
            if sent is not None:
                fut, started = sent
                result = fut.result()
            else:
                # (behind the lock too while readers are out at the same time: asklist)
                limiter = self.ahead.limiter if self.ahead is not None else self._shared_limiter or self.limiter
                result = llm.call(self.provider, limiter, req, should_stop=self.should_stop, on_wait=self.on_wait)
        except (BadOutput, OutputTruncated, Refused, RequestTooLarge) as e:
            self.store.add_usage(req.purpose, model, getattr(e, "usage", None),
                                 int((time.monotonic() - started) * 1000), e.code, self.round)
            self.answered = self.answered or isinstance(e, (BadOutput, OutputTruncated))
            raise
        finally:
            if self.noted:
                AskStore.write_state(self.dir, note=None)
                self.noted = False
        self.store.add_usage(req.purpose, result.model or model, result.usage, result.ms, "ok", self.round)
        self.answered = True
        if not self._busy_cleared:
            self._busy_cleared = True
            if self.store.get("busy_pauses", 0):
                self.store.put("busy_pauses", 0)      # the service answers again: a later outage starts short
        return result

    _busy_cleared = False
    _shared_limiter = None

    def share_limiter(self) -> None:
        """One lock for all, also when several ask for it at once."""
        if self._shared_limiter is None and self.limiter is not None:
            self.__dict__.setdefault("_shared_limiter", _Locked(self.limiter))

    def call_parallel(self, req: ChatRequest) -> ChatResult:
        """call() for requests that are out several at once (collect on a paid plan): the limiter behind a lock,
        no waiting note written (the ask's state belongs to the main thread), usage counted in the store (which
        locks itself)."""
        if self.provider is None:
            raise _Fail("ai_off", LABEL_AI_OFF)
        self.share_limiter()
        model = getattr(self.provider, "model", "") or ""
        started = time.monotonic()
        try:
            result = llm.call(self.provider, self._shared_limiter, req, should_stop=self.should_stop,
                              on_wait=_quiet_wait)
        except (BadOutput, OutputTruncated, Refused, RequestTooLarge) as e:
            self.store.add_usage(req.purpose, model, getattr(e, "usage", None),
                                 int((time.monotonic() - started) * 1000), e.code, self.round)
            raise
        self.store.add_usage(req.purpose, result.model or model, result.usage, result.ms, "ok", self.round)
        self.answered = True
        return result

    def busy_pause(self) -> float:
        """When a busy service is tried again: BUSY_PAUSES, the next one each time it is still busy."""
        try:
            n = max(0, int(self.store.get("busy_pauses", 0) or 0))
        except (TypeError, ValueError):
            n = 0
        self.store.put("busy_pauses", n + 1)
        self._busy_cleared = False
        return self.clock() + BUSY_PAUSES[min(n, len(BUSY_PAUSES) - 1)]

    def on_wait(self, seconds: float, why: str) -> None:
        s = max(1, round(seconds))
        note = {"minute_limit": WAIT_MINUTE, "offline": WAIT_OFFLINE}.get(why, WAIT_BUSY).format(s=s)
        AskStore.write_state(self.dir, note=note)
        self.noted = True
        self.store.event("wait", seconds=s, why=why)

    # ------------------------------------------------------------------ the round
    def run(self) -> int:
        try:
            return self._run()
        finally:
            if self.ahead is not None:
                self.ahead.close()

    def _run(self) -> int:
        try:
            self.start_round()
            self.plan_step()
            if self.plan.route == "answer":
                if self.uses_agent():
                    return self.agent_step()
                return self.answer_step()
            self.timeline_step()
            self.search_step()
            self.changes_before_start()
            self.confirm_step(self.store.ranked("queued"))
            return self.task_loop()
        except _Exit as e:
            return e.code
        except _Fail as e:
            self.requeue()
            return self.fail(e.code, e.label)
        except SpendLimit:
            self.requeue()
            return self.fail("spend", LABEL_SPEND)
        except QuotaExhausted as e:
            return self.pause("quota", e.resume_at, source=getattr(e, "source", None))
        except ProviderUnavailable as e:
            if e.offline:
                return self.pause("offline", self.clock() + OFFLINE_PAUSE)
            return self.pause("busy", self.busy_pause())
        except AuthFailed:
            self.requeue()
            return self.fail("auth", LABEL_AUTH)
        except TlsFailed:
            self.requeue()
            return self.fail("tls", LABEL_TLS)
        except Stopped:
            self.requeue()
            try:
                self.checkpoint()
            except _Exit as e:
                return e.code
            self.set_state("queued", LABEL_YIELD, why="yield", note=None)
            return EXIT_YIELD
        except Exception as e:
            # The task stays "running" with its attempt counted, as after a crash: the next round's
            # reset_running gives it back, or retires it after MAX_TASK_ATTEMPTS, so one bad task cannot fail
            # every later round.
            self.current = None
            log.error("ask %s stopped by an internal error: %s", self.tag, type(e).__name__, exc_info=self.debug)
            return self.fail("internal", LABEL_INTERNAL)

    def requeue(self) -> None:
        """The task being worked on goes back to pending (it was not answered)."""
        if self.current is not None:
            try:
                self.store.requeue_task(self.current.task_id)
            except Exception:
                pass
            self.current = None

    def start_round(self) -> None:
        self.round = int(self.store.get("round", 0) or 0) + 1
        self.store.put("round", self.round)
        self.store.reset_running()
        if self.round > 1:
            self.store.event("resumed", round=self.round)
        self.last_state = AskStore.read_state(self.dir).get("state")
        AskStore.write_state(self.dir, round=self.round, why=None, resume_at=None, note=None, error=None)
        log.info("ask %s round %d", self.tag, self.round)
        self.conn = indexdb.open_mail(self.session_dir)
        if not indexdb.has_index(self.conn):
            raise _Fail("index", LABEL_NO_INDEX)
        self.usage0 = self._tokens_sent()
        model = getattr(self.provider, "model", "") or "default"
        self.ledger = Ledger(self.ledger_path, model)
        self.limiter = Limiter(self.ledger, tpm=self.limits.tpm, rpd=self.limits.rpd, tpd=self.limits.tpd,
                               clock=self.clock, sleep=getattr(self.clock, "sleep", time.sleep),
                               probe_per_task=True, owner_set=getattr(self.limits, "owner_set", ()),
                               holder=holder_key(self.dir.name))
        if not built_list(self.store):
            # a finished list is never stopped or cut short as a whole: list_changes closes its typed changes
            self.checkpoint()

    # ------------------------------------------------------------------ step 2: plan
    def plan_step(self) -> None:
        plan = self.store.plan()
        if plan is None:
            self.set_state("planning", LABEL_PLANNING)
            request = str(self.store.get("request", "") or "")
            if self.store.get("kind") == "directory":
                plan = askplan.directory_plan(request)
            elif self.store.get("kind") == "mails":
                plan = mails.plan_for(request, self.conn, self.today) or askplan.mails_plan(None)
            elif self.store.get("kind") == "files":
                plan = _files_plan_for(request, self.conn, self.today)
            elif self.reworks_earlier(request):
                # "put that in a table" after an answer the AI looked up: that answer again in another shape, by
                # the lookup with it (no PLAN call), never a table read over every matching conversation (owner-4)
                plan = askplan.answer_plan(request)
            else:
                # the AI reads the question first (config.ASK_AI_FIRST); the rules only without it
                ai_first = config.ASK_AI_FIRST and self.provider is not None
                plan = None if ai_first else \
                    askplan.quick_route(request, today=self.today, stats=mails.mailbox_dates(self.conn))
                if plan is None:
                    try:
                        plan = askplan.make_plan(request, askplan.mailbox_stats(self.conn), self.call, self.today,
                                                 self.deep_chat())
                    finally:
                        self.limiter.release_probe()
            if plan.route == "person":
                self.resolve(plan, request)
            # "what did Ben say about the invoice? (follow-up: and the rate?)": never searched for "follow-up"
            plan.extra_terms = askchat.search_terms(request, plan.extra_terms)
            self.store.save_plan(plan)
            self.checkpoint()
        if plan.route == "unsupported":
            # A plan stored before every question was answered: it is answered in words now.
            request = str(self.store.get("request", "") or "")
            plan = askplan.answer_plan(request, source=plan.source)
            plan.extra_terms = askchat.search_terms(request, plan.extra_terms)
            self.store.save_plan(plan)
        self.plan = plan
        if plan.route in ("directory", "mails", "files"):
            if self.store.get("searched") is None:          # not built yet
                if plan.route == "directory":
                    request = str(self.store.get("request", "") or "")
                    narrows = askplan.directory_narrows(request)
                    ai = narrows and self.provider is not None
                    # "everyone except acmetalent": everyone, then the AI reads which of them as a change. Until
                    # it has, the list is not shown as done: everyone is not what the question asked for.
                    _build_directory(self.store, self.dir, self.conn, self.set_state, narrowing=ai)
                    if ai:
                        self.store.put("narrowing", True)
                        self.store.add_task("refine", [], [], {"text": request, "first": True,
                                                               "base_v": self.store.current_v()}, -100)
                    elif narrows:
                        _not_narrowed(self.store, "")
                elif plan.route == "files":
                    _build_files(self.store, self.dir, self.conn, self.set_state, self.today)
                else:
                    _build_mails(self.store, self.dir, self.conn, self.set_state, self.today)
            self.list_changes()
            raise _Exit(EXIT_DONE)
        if self.provider is None:
            raise _Fail("ai_off", LABEL_AI_OFF)
        if plan.route == "person":
            self.who = self.store.get("person")

    def list_changes(self) -> None:
        """Typed changes to a list made without the AI (people, emails) that the program could not make by
        itself, and the question's own narrowing ("everyone except acmetalent"): one REFINE call each. The list
        always ends done, with its own label and counts. A change the AI cannot make now (the allowance used up,
        the service busy, the key refused, Stop, the session ending) is closed with the reason in the chat; the
        whole list is never paused, cut short or failed for it. Only the question's own narrowing waits for the
        allowance (paused): until it is made, the question is not answered."""
        pending = self.store.tasks(status="pending", kinds=("refine",))
        if any(_first(t) for t in pending):
            self.narrowing = True
            self.set_state("searching", LABEL_NARROWING, narrowing=True, note=None, why=None, resume_at=None)
        if pending and self.provider is None:
            _close_changes(self.store, LABEL_AI_OFF)
        while self.store.pending_count():
            why = self.list_stop()
            if why:
                _close_changes(self.store, why)
                break
            task = self.store.next_task()
            if task is None:
                break
            if task.kind != "refine":
                self.store.finish_task(task.task_id, "failed", "not for a list")
                continue
            if not self.list_change(task):
                break
        self.list_done()

    def list_change(self, task: Task) -> bool:
        """One typed change (or the question's narrowing) sent to the AI. False when the AI cannot take more now
        (the changes left are closed with the reason)."""
        first, v0 = _first(task), self.store.current_v()
        self.current, self.answered = task, False
        try:
            self.dispatch(task)
        except SpendLimit:
            return self.list_change_failed(LABEL_SPEND)
        except QuotaExhausted as e:
            resume = float(e.resume_at or 0) or (self.clock() + 600)
            cause = self.quota_cause(getattr(e, "source", None))
            if resume >= self.deadline - SAFETY_MARGIN_S:
                why, again = {"free": WHY_QUOTA, "cap": WHY_CAP, "service": WHY_LIMIT}[cause], ""
            elif first:
                raise           # the question is not answered yet: it pauses, and narrows when the allowance returns
            else:
                why, again = NOW_QUOTA[cause], AGAIN_LATER
            return self.list_change_failed(why, again)
        except ProviderUnavailable as e:
            resume = float(e.retry_at or 0) or (self.clock() + 600)      # as pause() reads it
            if first and resume < self.deadline - SAFETY_MARGIN_S:
                raise           # tried again by itself when the service answers
            return self.list_change_failed(NOW_OFFLINE if e.offline else NOW_BUSY, AGAIN_SOON)
        except AuthFailed:
            self.broke = "auth"
            return self.list_change_failed(LABEL_AUTH)
        except TlsFailed:
            self.broke = "tls"
            return self.list_change_failed(LABEL_TLS)
        except Stopped:
            return self.list_change_failed(self.list_stop() or WHY_STOPPED)
        except Exception as e:
            log.error("ask %s list change stopped by an internal error: %s", self.tag, type(e).__name__,
                      exc_info=self.debug)
            return self.list_change_failed(NOW_INTERNAL, AGAIN_SOON)
        self.current = None
        if first:
            self.narrowed(v0)
        return True

    def list_change_failed(self, why: str, again: str = "") -> bool:
        self.current = None
        _close_changes(self.store, why, again)
        log.info("ask %s list change not made", self.tag)
        return False

    def list_stop(self) -> str | None:
        """Stop or the session's end, seen between the changes to a list: why the rest is not made."""
        if self._flag("stop.flag").exists():
            self._flag("stop.flag").unlink(missing_ok=True)
            return WHY_STOPPED
        if self.clock() >= self.deadline:
            return WHY_DEADLINE
        return None

    def narrowed(self, v0: int) -> None:
        """The question's own narrowing is made (or the AI found nothing to narrow): that version is what the
        question found, and the list's label counts its rows."""
        v = self.store.current_v()
        if v == v0:
            _not_narrowed(self.store, "")
            return
        self.store.put("found_v", v)
        self.store.put("narrowing", False)
        if self.store.get("narrowed_in_part"):       # some of its operations could not be applied
            self.store.put("not_narrowed", {"why": "", "part": True})
        try:
            n = int(table.counts(self.store, v).get("answer") or 0)
            total = int(table.counts(self.store, 1).get("answer") or 0)
        except Exception as e:
            log.info("ask %s narrowed counts unavailable: %s", self.tag, type(e).__name__)
            return
        if n < total:
            self.store.put("list_label", f"{_n(n)} of the {_n(total)} people and companies in this mailbox.")

    def list_done(self) -> None:
        label, fields = _list_done(self.store)
        if self.broke:
            fields["error"] = self.broke      # the Manager switches Ask off; the list itself stays done
        was = self.last_state
        self.set_state("done", label, **fields)
        if was != "done":
            self.store.event("done", label=label)
        self.narrowing = False

    def resolve(self, plan: Plan, request: str) -> None:
        """Person asks: the first person or candidate the question names; the others become "Also found"."""
        target = plan.person or request
        matches = funnel.resolve_person(self.conn, target)
        if not matches:
            # Nobody by that name writes or is written to here: the emails that mention it answer instead.
            name = (plan.person or request).strip()[:80]
            answer = askplan.answer_plan(request, source=plan.source)
            if plan.person:                 # searched for first: the emails that mention them, if any do
                who = textutil.emails_in(plan.person) or [plan.person.strip()[:80]]
                parts = {p.casefold() for p in re.findall(r"[\w.'-]+", who[0])}
                # "Zed Quill" as written: not "Quill" alone, which would find "Quillon" (the name is said once)
                rest = [w for w in answer.extra_terms if w.casefold() not in parts]
                answer.extra_terms = list(dict.fromkeys([who[0], *rest]))
                self.store.put("asked_about", who[0])
            answer.assumptions.append(f"No one called {name} is among this mailbox's senders and recipients, so "
                                      "the emails that mention the words of your question were read.")
            for key in ("route", "row_kind", "row_definition", "columns", "extra_terms", "assumptions",
                        "date_meaning", "person"):
                setattr(plan, key, getattr(answer, key))
            return
        who = matches[0]
        name, email = who.get("name") or "", who.get("email") or ""
        plan.person = f"{name} <{email}>" if name and email else (name or email or plan.person)
        self.store.put("person", who)
        self.store.put("also_found", matches[1:6])

    # ------------------------------------------------------------------ a question answered in words
    # ------------------------------------------------------------------ the AI looks things up (route "answer")
    def uses_agent(self) -> bool:
        """A question answered in words: the AI searches, counts and reads the emails itself (askagent), unless In
        depth was chosen (every conversation is read, round after round: answer_step) or the ask was begun the
        old way. Decided once, when the ask first answers."""
        if self.store.get("agent") is not None:
            return bool(self.store.get("agent"))
        if self.store.get("answer") is not None or self.store.get("searched") is not None:
            return False
        use = bool(config.ASK_AGENT) and not self.deep()
        self.store.put("agent", use)
        return use

    def agent_step(self) -> int:
        """The answer the AI works out step by step (askagent.run), stored with the emails it cites; then the
        changes typed after it (a row removed, "as a pdf"), each by one REFINE call, as for every list."""
        if self.provider is None:
            raise _Fail("ai_off", LABEL_AI_OFF)
        plan = self.plan
        if not plan.columns:
            plan.columns = mails.mail_columns()
            self.store.save_plan(plan)
        approved = None
        pending = self.store.get(askwork.PENDING_KEY)
        answer = self.store.get("answer")
        if isinstance(answer, dict) and answer.get("estimate") and isinstance(pending, dict) and \
                self.store.get("confirmed"):
            # Continue under an estimate (docs/ask-answer-contract.md): the step it held back runs now, past the
            # automatic budget, and the AI answers again with its result
            approved = pending.get("call")
            self.store.put("confirmed", False)
            self.store.put("answer", None)
        if self.store.get("answer") is None:
            self.set_state("reading", askagent.LABELS["think"])
            final = self.agent_answer(approved=approved)
            self.store_agent_answer(final)
            # no checkpoint here: the answer is whole, and a Stop pressed while it was written (or the session's
            # end) never turns it into a partial one. Typed changes below still see both (list_stop); the
            # manager clears a Stop flag left behind.
        self.list_changes()
        raise _Exit(EXIT_DONE)

    def shown_request(self) -> dict | None:
        """The request this message answers ("Do you want this?" was the reply before it): {call, question, text, request}."""
        aid = self.store.get("earlier_ask")
        if not isinstance(aid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", aid):
            return None
        path = self.dir.parent / aid
        if not (path / "ask.db").exists():
            return None
        try:
            with AskStore(path) as other:
                answer, call = other.get("answer"), other.get(askbrief.CALL_KEY)
                question = str(other.get(askbrief.QUESTION_KEY) or "")
        except (OSError, sqlite3.Error):
            return None
        brief = answer.get("brief") if isinstance(answer, dict) else None
        if not isinstance(brief, dict) or not isinstance(call, dict):
            return None
        return {"call": call, "question": question, "text": str(answer.get("text") or ""), "request": str(brief.get("request") or "")}

    def read_reply(self) -> None:
        """A message under "Do you want this?": the AI says whether it is a yes (no list of words decides it). A yes makes
        the shown request this question's own, and its held call runs with no other AI request to decide it. Anything
        else goes on as any message: the AI has the shown request before it, and reads the list as it was corrected. It
        is not asked back a second time."""
        if not self.store.get("ask_first") or self.store.get("agent_steps"):
            return
        card = self.shown_request()
        if card is None:
            return
        user = self.masker.mask(askbrief.approve_user(card["text"], str(self.store.get("shown") or self.store.get("request") or "")))
        system, schema = askbrief.APPROVE_SYSTEM, askbrief.APPROVE_SCHEMA
        req = ChatRequest(purpose="agent", system=system, user=user, schema_name="approve", schema=schema, max_output_tokens=400,
                          effort="low", est_input_tokens=llm.estimate_tokens(system + user + json.dumps(schema)))
        try:
            data = self.call(req).data
        except (_Fail, _Exit):
            raise
        except Exception as e:                  # noqa: BLE001 - not read as a yes: the request is shown again
            log.info("ask %s reply not read (%s)", self.tag, type(e).__name__)
            return
        if not isinstance(data, dict) or data.get("approves") is not True:
            if isinstance(data, dict) and data.get("approves") is False:
                self.store.put("ask_first", False)      # the user has said what they mean
            return
        self.store.put(askbrief.CALL_KEY, card["call"])
        self.store.put(askbrief.READ_AS_KEY, askbrief.judged_by(card["request"], card["question"]))
        self.store.put(askbrief.ASKED_KEY, card["request"])
        self.store.put("ask_first", False)

    def approved_call(self) -> dict | None:
        """The collect call of the request the user said yes to."""
        call = self.store.get(askbrief.CALL_KEY) if self.store.get(askbrief.ASKED_KEY) else None
        return call if isinstance(call, dict) else None

    def learn_plan(self) -> None:
        """A fresh server has not heard Groq state its limits yet, so a paid key would be sized as the free plan for
        its whole first question (a lookup-only answer). One tiny request first learns them; the ledger keeps them,
        so this runs about once per server. An owner's own limit settings or limits already known skip it, and a
        failed probe changes nothing (the question is sized as before)."""
        lim = getattr(self, "limiter", None)
        if self.provider is None or lim is None or lim.paid or lim._stated is not None or lim.owner_set:
            return
        system, user = "Reply with ok.", "ok"
        schema = {"type": "object", "additionalProperties": False, "required": ["ok"],
                  "properties": {"ok": {"type": "boolean"}}}
        req = ChatRequest(purpose="smoke", system=system, user=user, schema_name="probe", schema=schema,
                          max_output_tokens=200, effort="low",
                          est_input_tokens=llm.estimate_tokens(system + user + json.dumps(schema)))
        try:
            self.call(req)
        except (_Fail, _Exit):
            raise
        except Exception as e:                  # noqa: BLE001 - only the plan is learned; the question goes on
            log.info("ask %s plan probe failed (%s)", self.tag, type(e).__name__)
        self._paid_limits = None                # sized again from what Groq stated

    def agent_answer(self, approved: dict | None = None) -> askagent.Final:
        self.learn_plan()
        self.read_reply()
        request = str(self.store.get(askbrief.ASKED_KEY) or self.store.get("request", "") or "")
        base = getattr(self, "_base_limits", None) or self.limits
        room = askread.max_output(base, getattr(self.provider, "output_cap", None))
        # an owner's per-minute cap on a paid key stays in force (the limiter's tpm): a lookup never sizes past it
        size = askagent.sizes(self._paid(), base.max_request_tokens, room,
                              tpm=int(getattr(getattr(self, "limiter", None), "tpm", 0) or 0))
        box = askagent.Mailbox(self.conn, size, tz_min=textutil.tz_minutes(self.store.get("tz_min")),
                               cpt=self.ledger.chars_per_token(), today=self.today)
        owner = indexdb.owner(self.conn).get("email") or ""
        hint = agent_hint(self.plan)
        earlier, seen = self.earlier()
        # the emails the earlier answer cites ([#id] in it): this question may open them again ("the second one")
        if seen:
            box.ids |= {r[0] for r in self.conn.execute(
                "SELECT id FROM items WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(seen),))}
        stats = box.stats()
        extra = {}
        # the chat's memory keeps every turn (L7) on any plan; the workspace tools need a plan whose requests hold
        # them (askagent.full_tools): only then is the answer one with blocks (version 2)
        work = self.agent_work(box, size, approved)
        self._work = work
        if work is not None and not askagent.full_tools(size):
            work.add_turn("user", request)
        elif work is not None:
            box.work = work
            # what this chat and session already know, and what could not be read: in every request after the
            # static SYSTEM and functions (the prefix Groq caches), masked as everything sent
            brief_room = min(askwork.BRIEF_TOKENS, max(0, size.request_tokens // 16))
            extra = {"views": work.schema_text(), "unread": askwork.unread_line(self.session_dir),
                     # (the chat's last turns stand in the request itself: earlier)
                     "brief": "\n".join(x for x in (
                         askwork.brief_text(self.session_dir, work.chat, request, self.masker.mask, brief_room, turns=not earlier),
                         askwork.sources_text(self.conn, seen, self.masker.mask)) if x),
                     "catalog": self.masker.mask(box.catalog())}
            work.add_turn("user", request)          # L7: the message, verbatim
        earlier = askagent.fit_earlier(earlier, request, self.today, owner, stats, size, box.cpt, hint, **extra)
        head = askagent.head(request, self.today, owner, stats, earlier, hint, **extra)
        stored = self.store.get("agent_steps")
        # (a call held for the user's yes is no step done: an ask that ended right after it holds it again)
        steps = [s for s in stored if not str(s.get("result") or "").startswith(askbrief.HELD)] \
            if isinstance(stored, list) else []

        def label(text: str) -> None:
            self.set_state("reading", text, counts=None, **self.progress())

        try:
            if box.work is not None and approved:
                ran = work.run_approved()
                if ran is not None:
                    call, result = ran
                    steps.append({"action": {"tool": call.get("tool"), **{k: None for k in askagent.ARGS},
                                             "args": call.get("args") or {}},
                                  "result": result, "shown": [], "atts": [], "opened": [], "texts": [],
                                  "app": "The user pressed Continue under the estimate: this step ran in full.",
                                  **({"partial": work.partial, "agreed": work.approved_left or 0} if work.partial else {})})
                    self.store.put("agent_steps", steps[-askagent.MAX_STORED_STEPS:])
                self.store.put(askwork.PENDING_KEY, None)
            elif box.work is not None and not steps and self.approved_call() is not None:
                call = dict(self.approved_call())
                result = box.run({"tool": "collect", "args": call})
                steps.append({"action": {"tool": "collect", **{k: None for k in askagent.ARGS}, "args": call},
                              "result": result, "shown": sorted(box.ids), "atts": [], "opened": [], "texts": [],
                              "app": " ".join(["The user said yes to this request.", *box.app]),
                              **({"partial": box.partial} if box.partial else {})})
                self.store.put("agent_steps", steps[-askagent.MAX_STORED_STEPS:])
            elif box.work is not None and steps and steps[-1].get("partial") == "stopped":
                # the ask stopped inside a read: it reads the rest first (finished batches reuse their saved notes)
                last = steps[-1]
                act = dict(last.get("action") or {})
                ids0 = set(box.ids)
                call = {"tool": act.get("tool"), "args": {**(act.get("args") or {}), **({"continue": True} if act.get("tool") == "collect" else {})}}
                if "agreed" in last:        # the user's yes to its cost holds for the rest of it
                    work.approved, work.approved_left = call, last["agreed"] or None
                result = box.run(call)
                done = {k: v for k, v in last.items() if k not in ("partial", "app", "agreed")}
                done.update(result=result, shown=sorted(set(last.get("shown") or []) | (box.ids - ids0)))
                if box.app:
                    done["app"] = " ".join(box.app)
                if box.partial:
                    done["partial"] = box.partial
                    done.update({"agreed": work.approved_left or 0} if "agreed" in last else {})
                steps[-1] = done
                self.store.put("agent_steps", steps[-askagent.MAX_STORED_STEPS:])
            self.share_limiter()
            try:
                return askagent.run(self.call, box, question=request, head_text=head, steps=steps,
                                    save=lambda st: self.store.put("agent_steps", st), label=label,
                                    checkpoint=self.checkpoint, call_many=self.call_parallel)
            finally:
                self.limiter.release_probe()
        except askagent.Stop as e:
            log.info("ask %s lookup stopped: %s", self.tag, e)
            final = askagent.Final(failed=True, steps=len(steps))
            if box.work is not None:
                final.v, final.blocks, final.estimate = 2, work.answer_blocks(""), work.estimate
            return final

    def agent_work(self, box: askagent.Mailbox, size: askagent.Sizes, approved: dict | None) -> askwork.AgentWork | None:
        """The workspace tools of this ask (askwork), over its chat's workspace and the session's memory."""
        chat = workspace.chat_of(self.dir)
        if not workspace.valid_chat_id(chat):
            return None

        def progress(text: str, **counts) -> None:
            self.set_state("reading", text, counts={k: v for k, v in counts.items() if v is not None} or None,
                           **self.progress())

        tpm = int(getattr(getattr(self, "limiter", None), "tpm", 0) or 0)
        par = min(int(config.COLLECT_PARALLEL), self.parallel()) if self.provider is not None else 1
        return askwork.AgentWork(
            call_parallel=self.call_parallel if par > 1 else None, parallel=par,
            session_dir=self.session_dir, ask_dir=self.dir, ask=self.dir.name, chat=chat, conn=self.conn,
            masker=self.masker, call=self.call, cpt=box.cpt, tz_min=box.tz_min, today=self.today,
            room_tokens=max(2000, min(size.request_tokens, askagent.READ_REQUEST) - 2000 - size.answer_tokens // 2),
            result_chars=int(size.result_tokens * box.cpt), get=self.store.get, put=self.store.put,
            should_stop=self.should_stop, should_pause=lambda: self._flag("yield.flag").exists(),
            progress=progress, tpm=int(MINUTE_SHARE * tpm) if tpm else 0,
            # collect builds every request to fit this (input plus allowed output): the plan refuses one past it
            request_tokens=min(size.request_tokens, askagent.READ_REQUEST, tpm or size.request_tokens),
            approved=approved, where=lambda q: box._where(q)[:2], debug=self.debug,
            earlier_questions=self.earlier_questions(),
            ask_first=bool(config.ASK_CONFIRM and self.store.get("ask_first")),
            question=str(self.store.get("shown") or self.store.get("request") or ""))

    def earlier_questions(self, most: int = 3) -> list[str]:
        """The user's own earlier questions in this chat, oldest first (at most `most`, the latest ones): a
        follow-up ("now only the current ones", "and for 2023?") keeps the conditions they set, so collect is told
        them with the new message (its sheets are judged by the user's words). Empty when there are none."""
        out: list[str] = []
        seen: set[str] = set()
        aid = self.store.get("earlier_ask")
        while isinstance(aid, str) and re.fullmatch(r"[A-Za-z0-9_-]{6,40}", aid) and aid not in seen \
                and len(out) < most:
            seen.add(aid)
            path = self.dir.parent / aid
            if not (path / "ask.db").exists():
                break
            try:
                with AskStore(path) as other:
                    q = str(other.get(askbrief.ASKED_KEY) or other.get("shown") or other.get("request") or "").strip()
                    aid = other.get("earlier_ask")
            except (OSError, sqlite3.Error):
                break
            if q:
                out.append(q)
        return out[::-1]

    def reworks_earlier(self, request: str) -> bool:
        """A question typed after an answer the AI looked up that only asks for that answer in another shape ("put
        that in a table", "shorter", "as bullet points"): the message as typed (shown), or the follow-up with_context
        added to the question before."""
        aid = self.store.get("earlier_ask")
        if not isinstance(aid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", aid):
            return False
        said = [str(self.store.get("shown") or ""), request]
        if askchat.FOLLOW_UP in request:
            said.append(request.rsplit(askchat.FOLLOW_UP, 1)[1].rstrip(")"))
        if not any(askchat.reworks(x) for x in said if x):
            return False
        path = self.dir.parent / aid
        if not (path / "ask.db").exists():
            return False
        try:
            with AskStore(path) as other:
                ans = other.get("answer")
                return bool(ans.get("agent")) if isinstance(ans, dict) else bool(other.get("agent"))
        except (OSError, sqlite3.Error):
            return False

    def deep_chat(self) -> str:
        """In depth, typed after an answer: the chat before it (its earlier questions and answers, as the lookup is
        given them), for the PLAN call and every ANSWER call of its reading, so "and what about Marcus?" or "rename
        the vendor column" is read with what it refers to. Fitted to a quarter of one request (the newest turns
        first, askagent.fit_turns), so the conversations read still fill most of it. "" for any other question."""
        if getattr(self, "_deep_chat", None) is not None:
            return self._deep_chat
        chat = ""
        if self.deep() and self.store.get("earlier_ask"):
            try:
                turns, _ = self.earlier()
            except Exception:           # the chat only helps: the question is read without it
                log.info("ask %s earlier chat unavailable", self.tag, exc_info=self.debug)
                turns = []
            if turns:
                base = getattr(self, "_base_limits", None) or self.limits
                room = int(base.max_request_tokens // DEEP_CHAT_SHARE * self.ledger.chars_per_token())
                chat = askagent.fit_turns(turns, room)
        self._deep_chat = chat
        return chat

    def earlier(self) -> tuple[list[str], list[int]]:
        """The chat this question was typed in, before it: each earlier question with its answer, oldest first (a
        follow-up is asked as a new question after the one before it, which was asked after the one before that:
        the whole chain, so a table two messages back is still there after a "thanks"), for what it refers to
        ("and their rates?", "remove the last row"), and the emails those answers cite. Read from each ask's own
        store; empty when there is none."""
        turns: list[str] = []
        ids: list[int] = []
        visited: set[str] = set()
        aid = self.store.get("earlier_ask")
        while isinstance(aid, str) and re.fullmatch(r"[A-Za-z0-9_-]{6,40}", aid) and aid not in visited \
                and len(visited) < EARLIER_TURNS:
            visited.add(aid)
            path = self.dir.parent / aid
            if not (path / "ask.db").exists():
                break
            try:
                with AskStore(path) as other:
                    q = str(other.get("request", "") or "")
                    # its table's rows go where its grid stood: under the label the AI wrote above it ("**Larkspur
                    # Tech**"), before the words under it, never after all of them as if theirs
                    text, rows, cited = earlier_answer(_TableMarked(other))
                    before = other.get("earlier_ask")
            except (OSError, sqlite3.Error, table.OpError):
                break
            if q:
                turns.append(self._earlier_turn(q, text, rows))
                ids += cited
            aid = before
        turns.reverse()
        return turns, list(dict.fromkeys(ids))

    def _earlier_turn(self, q: str, text: str, rows: list[str]) -> str:
        """One earlier question and its answer, whole: the question, the answer's words and every row of its table
        (owner, 2026-12-17: the earlier answers are given whole, never cut); only a request that could not be sent
        at all is fitted (askagent.fit_earlier)."""
        if askagent.NOT_LOOKED_UP in text:     # said first, so an answer cut to fit still says it (askagent)
            text = f"{askagent.NOT_LOOKED_UP} {text.replace(askagent.NOT_LOOKED_UP, '').strip()}"
        # masked as everything Ask sends: a listed email's subject or sender comes straight from the mailbox
        mask = lambda t: self.masker.mask(textutil.clean_text(t))      # noqa: E731
        above, _, under = text.partition(askagent.TABLE_MARK)
        if not rows:
            above, under = "\n\n".join(x for x in (above.strip(), under.strip()) if x), ""
        # as the chat shows it: the words above the table, a blank line, the table, a blank line, the words under it
        out = f"Q: {mask(q)}\nA: {mask(above.strip())}"
        if rows:
            out += "\n\n" + "\n".join(map(mask, rows))
        if under.strip():
            out += "\n\n" + mask(under.strip())
        return out

    def store_agent_answer(self, final: askagent.Final) -> None:
        """The answer, its numbered sources, and its table: the AI's own rows, the exact emails it asked to list,
        or (a sentence answer) the emails it cites, kept for downloads and Sources but not shown as a table. The
        text is the AI's own, whole (askagent.finish): no line of the app's is put in or added to it. Only an AI
        that gave no answer at all is said so (NO_ANSWER), in one line."""
        tz = textutil.tz_minutes(self.store.get("tz_min"))
        # where the AI's table stood in its words (askagent.TABLE_MARK): its grid is shown there, under the label
        # it wrote above it and before the words it wrote after it
        old = bool(config.ASK_CHECK_REPAIR)         # the old check path (its tests): its notes and lines too
        # the AI's words as it wrote them (the old path moved a cite out of **bold**; the chat draws it inside)
        own_text, table_at = table_place((_cites_out_of_bold(final.text) if old else final.text).strip(),
                                         bool(final.columns))
        has_blocks = final.v == 2 and any((final.blocks or {}).values())
        if not own_text and not final.rows and not final.emails_query and not has_blocks:
            final.failed = True         # only the place of a table whose every row was left out
        # the AI did answer, and the check left every value of it out (none was in an email it was shown): never
        # "the AI service could not answer", which sends people to ask again for the same answer
        unconfirmed = final.failed and final.dropped > 0
        if unconfirmed:
            final.failed = False
        # it looked things up and ended with calls, no answer (a call where only an answer could be taken, replies
        # it could not read): never "the AI service gave no answer", which reads as a service that did nothing
        looked = final.failed and int(final.steps or 0) > 0
        # a failure is said in one line; NOT_CONFIRMED only on the old path (nothing is left out otherwise)
        text = own_text or (NOT_CONFIRMED if unconfirmed else NO_ANSWER_LOOKED if looked else
                            NO_ANSWER if final.failed else "")
        sources = list(final.sources) if own_text or not final.failed else []
        if final.columns and not re.search(r"\[\d{1,4}\]", text):
            # a table whose text cites no email: the AI's Sources would be the emails it opened, not those its rows
            # came from; each row keeps its own emails (shown after the numbered ones)
            sources = []
        listed: list[int] = []
        count = None
        if final.emails_query:
            try:
                box = askagent.Mailbox(self.conn, askagent.sizes(True, 6500, 2500), tz_min=tz)
                where, args, _ = box._where(final.emails_query)
                count = box._total(where, args)
                listed = [r[0] for r in self.conn.execute(
                    f"SELECT i.id FROM items i WHERE {where} ORDER BY i.date DESC LIMIT ?", [*args, mails.MAX_MAILS])]
            except (search.SearchError, sqlite3.Error):
                listed, count = [], None
        # A table is shown when the AI wrote one, or when the answer is the list itself (show_emails, no words).
        # An answer in words that comes with its emails ("We received 243 emails in September.", whose count gives
        # them) keeps them as its rows, for "as excel", the zip and "show me those emails", never as a grid under
        # the sentence the user asked for.
        shown_table = bool(final.columns) or (bool(listed) and not own_text)
        row_items = [i for _, ids in final.rows for i in ids] if final.columns else []
        metas = people.item_metas(self.conn, list(dict.fromkeys([*sources, *row_items, *listed])))
        if final.columns:
            # its columns as it wrote them, in its order (the old path matched them to the columns asked for)
            question = self.store.get("shown") or self.store.get("request") or ""
            cols, rows = _agent_table(final, askplan.requested_columns(question) if old else None, blank_missing=old)
            self.store.put("agent_table", True)
        else:
            ids = listed or sources
            rows, more = mails.rows_for_items(self.conn, ids, tz_min=tz)
            metas += more
            cols = mails.mail_columns()
        for r, rid in zip(rows, self.store.row_ids_for([[r.row_key] for r in rows]), strict=True):
            r.row_id = rid
        rev = self.store.replace_rows(rows, [])
        self.store.add_items_meta(metas)
        self.plan.columns = cols
        self.store.save_plan(self.plan)
        self.store.put("columns", cols)
        if old and (not final.file or final.file == "none"):
            # the old path: the format the question asks for, said as a format ("… in excel", "as a pdf"). Else
            # no rule reads the message for a format: a file is started only when the AI itself asks for one, and
            # every format is a button under every reply (owner, 2026-12-17: "everything should be ai")
            said = askchat.wants_for(str(self.store.get("request", "") or ""), "answer") or self.store.get(
                "want_format")
            final.file = said if said in askagent.FORMATS else "none"
        if final.file != "none":
            self.store.put("want_format", final.file)
        if old and not text and listed:
            # the list alone (show_emails, no words): what it is, said from its query (r5-product-4)
            text = list_headline(count or len(listed), final.emails_query, cut=(count or 0) > len(listed))
        if old and not text and final.columns:
            # an answer that is only a table: a line to lead it, so the chat shows it as this answer (with what
            # was left out) and never as "I found 3 emails"
            text = f"{_count(len(final.rows), 'row')}."
        # else the list or the table alone is the answer, with no line of the app's above it
        answer = {"text": text, "parts": [], "sources": [{"item_id": i} for i in sources],
                  "convs": 0, "emails": len(sources), "quoted": len(sources), "failed": final.failed,
                  "items": sources, "agent": True, "table": shown_table, "dropped": final.dropped,
                  "steps": final.steps, "file": final.file if final.file in askagent.FORMATS else "none",
                  # words the AI wrote (not only the "12 rows." line that leads a table alone): the files keep them
                  "own_text": bool(own_text)}
        if count is not None:
            answer["count"] = count
        if final.columns and own_text and table_at is not None:
            answer["table_at"] = table_at           # its grid goes after text[:table_at] (chat, files, follow-ups)
        if listed and not final.columns:
            answer["listed"] = len(listed)          # its rows are the emails it lists (or counts), not its cites
        if unconfirmed:
            answer["unconfirmed"] = True
        if final.v == 2:
            # docs/ask-answer-contract.md: the AI's words with marker lines, and the blocks they place (tables drawn
            # page by page from the chat's saved results, charts, files); an estimate waits for Continue
            blocks = final.blocks or askwork.empty_blocks()
            answer.update(v=2, blocks=blocks, estimate=final.estimate)
            checks = getattr(final, "checks", None)
            if checks:
                answer["checks"] = checks       # the quiet prose check (askagent.prose_numbers): for review only
            if not final.failed:
                answer["failed"] = False
            if final.brief:
                answer["brief"] = final.brief       # the request waits for the user's yes: nothing was read yet
            if changed := self.store.get(askrules.CHANGED):
                answer["rules"] = changed           # what the user's browser keeps for their later questions
            if not final.estimate:
                self.store.put(askwork.PENDING_KEY, None)
        work = getattr(self, "_work", None)
        if work is not None:
            # L7: the answer verbatim, with what it placed
            blocks = answer.get("blocks") or {}
            work.add_turn("assistant", text, {"results": sorted(blocks.get("tables") or {}),
                                              "charts": sorted(blocks.get("charts") or {}),
                                              "files": sorted(blocks.get("files") or {})})
            work.close()
            self._work = None
        AskStore.write_state(self.dir, counts=None)         # the step counts end with the work
        used_ids = set(sources) | set(row_items)
        matched = 0 if final.failed else _matched_of(self.store.get("agent_steps"), used_ids)
        if matched:
            # "Answered from 4 of the 28 emails that match": a summary of a few of many is never taken for all
            answer["matched"] = matched
        self.store.put("answer", answer)
        self.store.put("searched", {"agent": True})
        n = len(rows)
        used = len(used_ids)
        est = final.estimate if final.v == 2 else None
        label = (LABEL_NO_ANSWER_LOOKED if looked else "Not answered: the AI service gave no answer." if final.failed
                 else LABEL_BRIEF if final.brief else estimate_label(est) if est else LABEL_NOT_CONFIRMED if unconfirmed else
                 f"Answered from {used:,} of the {_count(matched, 'email')} that match." if matched else
                 f"Answered from {_count(used, 'email')}." if used else "Answered.")
        self.store.put("list_label", label)
        self.store.put("empty_label", None if (n or text) else label)
        self.store.event("rows", rows_rev=rev, rows=n, review=0, outside=0)

    def answer_step(self) -> int:
        """Search the conversations that match the question best, send as many as fit in one request, and
        keep the AI's written answer with the emails it quotes (as a mail-list table). Resumable: each part is
        skipped once stored."""
        if self.provider is None:
            raise _Fail("ai_off", LABEL_AI_OFF)
        plan = self.plan
        if not plan.columns:
            plan.columns = mails.mail_columns()
            self.store.save_plan(plan)
        if self.store.get("searched") is None:
            self.set_state("searching", LABEL_SEARCHING)
            self.answer_search()
            self.checkpoint()
        if self.store.get("answer") is None and self.deep():
            tried = {r.conv for r in self.store.ranked()}
            self.confirm_step(self.answer_candidates(ANSWER_CONVS).ranked, answer=True, tried=tried)
        if self.store.get("answer") is None and not (self.deep() and self.deep_left()):
            sent = [u for u in self.store.units() if u.status == "unread"] or self.store.units()
            if not sent:
                self.found_none()
            else:
                self.set_state("reading", LABEL_ANSWERING, **self.progress())
                self.answer_call(sent)
        if self.deep() and not self.store.tasks(status="pending", kinds=("read_more",)):
            # In depth: every part of every conversation, round after round (a "read more" waiting does it below)
            self.deep_rounds()
            if self.store.get("answer") is None:        # nothing in any conversation to send
                self.found_none()
        while True:             # "read more" typed after the answer: the next conversations, merged into it
            task = self.store.next_task()
            if task is None:
                break
            if task.kind != "read_more":
                self.store.finish_task(task.task_id, "failed", "not for a written answer")
                continue
            self.current = task
            self.answer_more(task)
            self.current = None
        answer = self.store.get("answer") or {}
        rev = int(self.store.get("rows_rev", 0) or 0)
        n = int(answer.get("convs") or 0)
        label = f"Answered from {_count(n, 'conversation')}." if n else "Answered: no emails matched."
        total, read = self.answer_counts()
        if self.deep():
            # never a complete label while a part is left: what was read, of every part kept, says so
            if total > read:
                label = f"Answered: {answer_read_note(self.store)}"
            if answer.get("failed"):
                label = f"Not answered: the AI service gave no answer. {answer_read_note(self.store)}"
        else:
            if n and total > read:
                label = f"Answered: {read_note(read, total, self.newest())} Say “read more” to read the next ones."
            if answer.get("failed"):
                label = f"Not answered: the AI service gave no answer from {_count(n, 'conversation')}."
        if not answer.get("parts") and not n:
            self.store.put("empty_label", answer.get("text") or label)
        label = _with_left_out(self.store, label)
        prog = self.progress()
        self.store.event("rows", rows_rev=rev, rows=prog["rows"], review=prog["review"], outside=prog["outside"])
        self.set_state("done", label, why=None, resume_at=None, note=None, read_more=max(0, total - read), **prog)
        self.store.event("done", label=label)
        return EXIT_DONE

    def found_none(self) -> None:
        """A written answer with no email to read: says what was looked for, and where."""
        plan = self.plan
        words = ", ".join(funnel.answer_words(plan)[:4]) or "the words of your question"
        where = "in this mailbox"
        if plan.date_from or plan.date_to:
            where = (f"from {plan.date_from} to {plan.date_to}" if plan.date_from and plan.date_to else
                     f"since {plan.date_from}" if plan.date_from else f"up to {plan.date_to}")
        self.store.put("answer", {"text": f"I found no emails about {words} {where}.", "parts": [], "convs": 0,
                                  "emails": 0})

    # ------------------------------------------------------------------ check before reading
    def changes_before_start(self) -> None:
        """Messages typed while a read waits for Start (a change to the table a typed change made bigger, "read
        the rest"): made now, each by its REFINE call, before the read's cost is shown again (estimated again,
        for what the change made of it). Never queued behind a read that has not started: there they were never
        made, and their message said "Working on it…" for good. The reading they add waits for Start too."""
        if self.store.get("confirmed") or not self.store.get("stopped"):
            return
        while self.store.tasks(status="pending", kinds=("refine",)):
            self.checkpoint()
            task = self.store.next_task()
            if task is None:
                return
            if task.kind != "refine":           # a reading task first: it waits for Start with the read
                self.store.requeue_task(task.task_id)
                return
            self.current = task
            self.answered = False
            self.dispatch(task)
            self.current = None

    def confirm_step(self, convs: list, *, answer: bool = False, tried: set | None = None) -> None:
        """Before the first read: what it will send and cost. In depth waits for Start (Continue); Moderate
        starts at once, unless the read is big (big_read). Start sets "confirmed" (sessions.continue_ask), so
        later rounds read on. A read that waited for Start for what a typed change added (widen, more) still
        says so when its cost is shown again."""
        if self.store.get("confirmed") or not convs:
            return
        before = self.store.get("estimate") if self.store.get("stopped") else None
        kept = {k: before[k] for k in ("widen", "more") if isinstance(before, dict) and before.get(k)}
        est = None
        room = self.read_room()
        if not self.deep():
            # Moderate reads what the search found and starts at once: a question left waiting for a button reads
            # as "not started" (the owner, 2026-12-16). Only a big read (hundreds of emails, hundreds of AI calls,
            # or on the free plan more than today's allowance holds) shows its cost first: "how many emails each
            # month, as a table" once started ~1,600 calls unasked; "list every placement" used a person's whole
            # day on the free plan.
            if len(convs) >= BIG_READ_MIN or (room is not None and len(convs) >= FREE_ESTIMATE_MIN):
                est = self.estimate(convs, answer=answer, tried=tried or set())
            if est is None or not self.big_read(len(convs), est, room):
                self.store.put("confirmed", True)
                return
        est = est or self.estimate(convs, answer=answer, tried=tried or set())
        self.wait_for_start(est, room, **kept)

    def wait_for_start(self, est: dict, room: dict | None, **extra) -> None:
        """The read waits for Start: its estimate (with what share of today's allowance it takes, on the free
        plan) is kept for the page, and nothing is sent before."""
        est = {**est, **self.room_facts(est, room), **extra}
        self.store.put("estimate", est)
        self.store.put("confirmed", False)
        self.store.put("stopped", True)
        label = confirm_label(est)
        self.set_state("partial", label, why="confirm", note=None, resume_at=None, **self.progress())
        self.store.event("partial", label=label)
        log.info("ask %s waits for Start: %d conversations, about %d tokens", self.tag, est["convs"], est["tokens"])
        raise _Exit(EXIT_DONE)

    def big_read(self, n: int, est: dict, room: dict | None) -> bool:
        """A Moderate read that shows its cost first: BIG_READ_CONVS conversations or more, an estimate above
        config.AI_CONFIRM_COST, or on the free plan more than this browser can still spend today or more than
        FREE_READ_DAY_SHARE of what is left of the day (the estimate taken SHARE_MARGIN larger)."""
        if n >= BIG_READ_CONVS or est["cost"] >= config.AI_CONFIRM_COST:
            return True
        if room is None:
            return False
        tokens = int(est.get("tokens") or 0) * SHARE_MARGIN
        share, day = room.get("share"), room.get("day")
        return (share is not None and tokens > share) or (day is not None and tokens > FREE_READ_DAY_SHARE * day)

    def read_room(self) -> dict | None:
        """What the free plan can still spend today, in tokens: {"day": left of the day's allowance (the whole
        site), "share": left of this browser's share (sessions writes it when the round starts; less what this
        round spent since), "tpd": the day's allowance}. None when no daily token limit holds (a paid plan)."""
        limiter = getattr(self, "limiter", None)
        if limiter is None or self._paid() or limiter.tpd is None:
            return None
        try:
            day = limiter.allowance().get("tokens_left")
        except Exception:
            day = None
        share = self.store.get("share_left")
        if isinstance(share, (int, float)) and not isinstance(share, bool):
            share = max(0, int(share) - max(0, self._tokens_sent() - int(getattr(self, "usage0", 0) or 0)))
        else:
            share = None
        return {"day": None if day is None else int(day), "share": share, "tpd": int(limiter.tpd)}

    def room_facts(self, est: dict, room: dict | None) -> dict:
        """On the free plan, what share of today's AI allowance a read takes ("day_pct") and this browser's share
        of the day ("share_pct", in server mode), for the Start card and its label."""
        if room is None or not room.get("tpd"):
            return {}
        tokens = int(est.get("tokens") or 0)
        out = {"day_pct": max(1, round(100 * tokens / room["tpd"]))}
        if room.get("share") is not None:
            out["share_pct"] = round(100 * config.ASK_USER_SHARE)
            if room["share"] > 0:
                # why it waits when the day is far from used: what this browser can still spend today
                out["share_left_pct"] = max(1, min(999, round(100 * tokens / room["share"])))
        return out

    def estimate(self, convs: list, *, answer: bool, tried: set) -> dict:
        """What reading these conversations will send: conversations, emails, attachments, tokens (a sample
        cut into units, scaled), dollars at config.AI_PRICE_* and minutes at this plan's speed."""
        n = len(convs)
        step = max(1, n // ESTIMATE_SAMPLE)
        sample = convs[::step][:ESTIMATE_SAMPLE]
        us, _, _ = units.build_units(
            self.conn, self.session_dir / "blobs", sample, self.plan, Masker(),
            unit_tokens=self.limits.unit_tokens, resume_tokens=self.limits.resume_tokens,
            cpt=self.ledger.chars_per_token(), start_unit=1, start_e=1, start_a=1, sent=set(), deep=self.deep())
        data = sum(u.est_tokens for u in us) * n / max(1, len(sample))
        if answer:       # rounds of one request each, every one with the answer so far
            _, room = self.answer_room()
            # every part is sent, packed into rounds as deep_batch packs them; each round's emails get what the
            # answer so far (about half the answer room) leaves of the request
            per = max(DEEP_MIN_BUDGET, self.answer_budget() - room // 2)
            calls = math.ceil(_rounds([u.est_tokens for u in us], per) * n / max(1, len(sample)))
            prompt = data + calls * (CALL_OVERHEAD + room // 2)
            output = calls * (CALL_REASONING + room // 2)
        else:
            # batched and split as they will be sent, answers counted per email (as eta does)
            room = askread.max_output(self.limits, getattr(self.provider, "output_cap", None))
            sent = self._calls(us, askread.answer_rate(self.store), room)
            scale = n / max(1, len(sample))
            calls = math.ceil(len(sent) * scale)
            prompt = sum(p for p, _ in sent) * scale
            output = sum(spent - p for p, spent in sent) * scale
        cost = config.ai_cost(prompt, output)
        rate = max(1000, self.limits.tpm)
        if self._paid():        # calls at once read faster, up to the plan's per-minute limit
            rate = min(PAID_TOKENS_PER_MINUTE * self.parallel(), MINUTE_SHARE * self.limiter.tpm)
        arg = json.dumps([r.conv for r in convs])
        emails, atts = self.conn.execute(
            """SELECT count(DISTINCT f.item_id), count(a.blob) FROM ix.item_flags f
               LEFT JOIN attachments a ON a.item_id = f.item_id AND a.inline = 0 AND a.embedded_item_id IS NULL
               WHERE f.conv IN (SELECT value FROM json_each(?))""", (arg,)).fetchone()
        return {"convs": n, "emails": int(emails or 0), "atts": int(atts or 0), "tokens": int(prompt + output),
                "cost": round(cost, 2), "minutes": max(1, math.ceil((prompt + output) / rate)),
                "deep": self.deep(), "read": len(tried), "parts": round(len(us) * n / max(1, len(sample)))}

    def deep(self) -> bool:
        """In depth was chosen: everything is read and sent (units.build_units deep)."""
        return self.store.get("depth") == "deep"

    def newest(self) -> bool:
        """No email held the words of the question: the newest conversations were read in their place."""
        return bool(self.store.get(NEWEST))

    def answer_counts(self) -> tuple[int, int]:
        """(matching conversations, conversations read) of a written answer. In depth counts a conversation read
        only when every part of it was (answer_reading)."""
        info = answer_reading(self.store)
        return info["total"], info["read"]

    def _deep_answer(self) -> bool:
        """In depth, answered in words by reading every conversation (answer_step), not by the lookup AI."""
        return (self.deep() and self.store.get("answer_total") is not None and not self.store.get("agent")
                and (self.plan is None or self.plan.route == "answer"))

    def answer_budget(self) -> int:
        total, room = self.answer_room()
        overhead = llm.estimate_tokens(prompts.ANSWER_SYSTEM + json.dumps(prompts.answer_schema())) + \
            llm.estimate_tokens(str(self.store.get("request", "") or "")) + 200
        chat = self.deep_chat()
        if chat:
            overhead += llm.estimate_tokens(chat) + 40
        return max(600, total - room - overhead)

    def answer_units(self, ranked: list, budget: int, used: int = 0) -> list:
        """Cut these conversations into units, best first, as many as fit in `budget` tokens (`used` already
        taken); keeps the units and returns the conversations kept."""
        if self.deep():
            return self.deep_units(ranked, budget, used)
        plan = self.plan
        kept = []
        for r in ranked:
            ids = self.store.next_ids()
            left: dict = {}
            new_units, blocks, metas = units.build_units(
                self.conn, self.session_dir / "blobs", [r], plan, self.masker,
                unit_tokens=self.limits.unit_tokens, resume_tokens=self.limits.resume_tokens,
                cpt=self.ledger.chars_per_token(), start_unit=ids["unit"], start_e=ids["e"], start_a=ids["a"],
                sent=set(), left_out=left, deep=self.deep())
            size = sum(u.est_tokens for u in new_units)
            if not new_units or ((kept or used) and used + size > budget):
                continue
            if not kept and not used and size > budget:    # the best conversation alone is too long: its first parts
                cut = new_units
                new_units = _first_units(new_units, budget)
                keep_ids = {u.unit_id for u in new_units}
                blocks = [b for b in blocks if b.unit_id in keep_ids]
                # the emails only in the parts left out are not read: counted with the conversation's first unit
                sent_items = {i for u in new_units for i in u.item_ids}
                gone = {i for u in cut if u.unit_id not in keep_ids for i in u.item_ids} - sent_items
                if gone:
                    first = left.setdefault(new_units[0].unit_id, {})
                    first["emails"] = int(first.get("emails") or 0) + len(gone)
                # the later parts of an email or attachment sent only in part: said too, never gone unseen
                halves = sum(1 for u in cut if u.unit_id not in keep_ids and set(u.item_ids) <= sent_items)
                if halves:
                    left.setdefault(new_units[0].unit_id, {})["parts_cut"] = halves
            r.status = "unit"
            kept.append(r)
            used += sum(u.est_tokens for u in new_units)
            self.store.add_units(new_units, blocks, metas)
            keep_left_out(self.store, left, [u.unit_id for u in new_units])
            if used >= budget:
                break
        return kept

    # ------------------------------------------------------------------ In depth: every part, round after round
    def deep_units(self, ranked: list, budget: int, used: int = 0) -> list:
        """In depth: each conversation is cut into all of its parts and every part is kept (unread), best first,
        until the parts not read yet fill `budget` tokens. The parts that do not fit this round are sent in the
        next ones: none is ever thrown away. A conversation with nothing to send counts as tried (read)."""
        kept = []
        for r in ranked:
            if used >= budget:
                break
            ids = self.store.next_ids()
            left: dict = {}
            new_units, blocks, metas = units.build_units(
                self.conn, self.session_dir / "blobs", [r], self.plan, self.masker,
                unit_tokens=self.limits.unit_tokens, resume_tokens=self.limits.resume_tokens,
                cpt=self.ledger.chars_per_token(), start_unit=ids["unit"], start_e=ids["e"], start_a=ids["a"],
                sent=set(), left_out=left, deep=True)
            r.status = "unit"
            kept.append(r)
            if new_units:
                self.store.add_units(new_units, blocks, metas)
                keep_left_out(self.store, left, [u.unit_id for u in new_units])
                used += sum(u.est_tokens for u in new_units)
            self.store.save_ranked([r])     # tried, with its parts kept: never cut again
        return kept

    def deep_tried(self) -> set:
        """In depth: the conversations already cut into parts."""
        return {r.conv for r in self.store.ranked()} | {u.conv for u in self.store.units()}

    def deep_left(self) -> bool:
        """In depth: a part not read yet, a part with no answer that may be sent again, or a conversation not cut
        into parts yet."""
        tries = self.store.get(DEEP_TRIES) or {}
        for u in self.store.units():
            if u.status == "unread" or (u.status == "failed" and int(tries.get(u.unit_id) or 0) < MAX_PART_TRIES):
                return True
        return len(self.deep_tried()) < int(self.store.get("answer_total") or 0)

    def deep_budget(self, before: dict | None) -> int:
        """In depth: the tokens one round's parts may take; the answer so far goes whole with them."""
        earlier = ""
        if isinstance(before, dict) and before.get("text") and not before.get("failed"):
            earlier = str(before["text"])
        return max(DEEP_MIN_BUDGET, self.answer_budget() - (llm.estimate_tokens(earlier) + 80 if earlier else 0))

    def deep_batch(self, budget: int) -> list[Unit]:
        """In depth: the parts not read yet, in order (best conversation first, each from its start), as many as
        fit in `budget` (always one); the rest wait for the next round."""
        out, used = [], 0
        for u in self.store.units("unread"):
            if out and used + u.est_tokens > budget:
                break
            out.append(u)
            used += u.est_tokens
        return out

    def deep_next(self, before: dict) -> tuple[list, list]:
        """In depth: one round. More conversations are cut when the parts waiting do not fill the round; once
        every part was sent, the parts with no answer are sent again (up to MAX_PART_TRIES times each, so one
        part that never gets an answer cannot hold up the others); the parts that fit are sent with the answer so
        far (`before`), which the AI merges with. Returns (the conversations cut, the parts sent)."""
        budget = self.deep_budget(before)
        used = sum(u.est_tokens for u in self.store.units("unread"))
        kept: list = []
        if used < budget and len(self.deep_tried()) < int(self.store.get("answer_total") or 0):
            tried = self.deep_tried()
            result = self.answer_candidates(len(tried) + ANSWER_CONVS)
            self.store.put("answer_total", max(len(result.ranked), int(self.store.get("answer_total") or 0)))
            self.store.put(NEWEST, bool(self.store.get(NEWEST)) and _stand_ins(result.ranked))
            kept = self.deep_units([r for r in result.ranked if r.conv not in tried], budget, used)
        if not self.store.units("unread"):
            tries = self.store.get(DEEP_TRIES) or {}
            for u in self.store.units("failed"):
                if int(tries.get(u.unit_id) or 0) < MAX_PART_TRIES:
                    self.store.set_unit_status(u.unit_id, "unread")
        sent = self.deep_batch(budget)
        if sent:
            self.set_state("reading", LABEL_ANSWERING, **self.progress())
            self.answer_call(sent, earlier=before)
        return kept, sent

    def deep_rounds(self) -> int:
        """In depth: rounds until no part is left unread (or to send again) and every conversation was cut. Stops
        after DEEP_FAILED_ROUNDS rounds in a row with no answer; the parts left are kept, and the label says what
        was read. Returns how many parts were sent."""
        sent_n, failed_rounds = 0, 0
        while failed_rounds < DEEP_FAILED_ROUNDS and self.deep_left():
            self.checkpoint()
            _, sent = self.deep_next(dict(self.store.get("answer") or {}))
            if not sent:
                break
            sent_n += len(sent)
            after = self.store.get("answer") or {}
            failed_rounds = failed_rounds + 1 if after.get("failed") or after.get("failed_more") else 0
        return sent_n

    def deep_more(self, task: Task) -> None:
        """"read more" after an In depth answer: the parts not read yet, round after round; parts the AI service
        gave no answer for are sent again (asked for again, their tries start over)."""
        self.store.put(DEEP_TRIES, {})
        before = answer_reading(self.store)["parts_read"]
        sent = self.deep_rounds()
        note = answer_read_note(self.store) or ""
        if not sent:
            self.store.finish_chat(task.task_id, f"There was nothing more to read: {note}".strip(), "said")
            self.store.finish_task(task.task_id, "done")
            return
        more = answer_reading(self.store)["parts_read"] - before
        if more <= 0:
            reply = f"The AI service gave no answer from the next parts; the answer is as before. {note}"
            state = "error"
        else:
            reply, state = f"Read {_count(more, 'more part')}: {note}", "done"
        self.store.finish_chat(task.task_id, reply.strip(), state)
        self.store.finish_task(task.task_id, "done")
        self.store.event("refined", v=self.store.current_v(), more=True)

    @staticmethod
    def deep_titles(store: AskStore, todo: list[Unit], unit_dicts: list[dict]) -> None:
        """In depth: a part sent without the other parts of its conversation says so in its title ("part 2 of 5"),
        so the AI never takes the second half of a thread for the whole of it."""
        n_parts: dict[str, int] = {}
        for u in store.units():
            n_parts[u.conv] = n_parts.get(u.conv, 0) + 1
        here: dict[str, int] = {}
        for u in todo:
            here[u.conv] = here.get(u.conv, 0) + 1
        for u, d in zip(todo, unit_dicts):
            n = n_parts.get(u.conv, 0)
            if n > 1 and here.get(u.conv, 0) < n:
                d["title"] = (f"{d.get('title') or ''} (part {u.part} of {n} of this conversation; its other parts "
                              "are sent in other requests)").strip()

    def answer_more(self, task: Task) -> None:
        """"read more" after a written answer: the next most relevant conversations (the search again, less those
        already tried), as many as fit in one request, read with the answer so far, which the AI merges with."""
        if self.deep():
            return self.deep_more(task)
        before = dict(self.store.get("answer") or {})
        kept, sent = self.answer_next(before)
        total = int(self.store.get("answer_total") or 0)
        if not sent:
            _, read = self.answer_counts()
            note = read_note(read, total, self.newest())
            self.store.finish_chat(task.task_id, f"There was nothing more to read: {note}", "said")
            self.store.finish_task(task.task_id, "done")
            return
        after = self.store.get("answer") or {}
        _, read = self.answer_counts()
        if after.get("failed_more"):
            nxt = _count(len({u.conv for u in sent}), "conversation")
            reply = (f"The AI service gave no answer from the next {nxt}; the answer is as before. Say “read more” "
                     "to try again.")
            state = "error"
        else:
            reply = f"Read {_count(len(kept), 'more conversation')}: {read_note(read, total, self.newest())}"
            left = max(0, total - read)
            reply += f" {_n(left)} left; say “read more” again for the next ones." if left else " That is all of them."
            state = "done"
        self.store.finish_chat(task.task_id, reply, state)
        self.store.finish_task(task.task_id, "done")
        self.store.event("refined", v=self.store.current_v(), more=True)

    def answer_next(self, before: dict) -> tuple[list, list]:
        """The next conversations of a written answer (the search again, less those already tried), as many as
        fit in one request, read with the answer so far (`before`), which the AI merges with. Returns (the
        conversations kept, the units sent); nothing is called when no unit is left to send."""
        if self.deep():
            return self.deep_next(before)
        tried = {r.conv for r in self.store.ranked()}
        for u in self.store.units("failed"):          # cut from an earlier request to fit: read now
            self.store.set_unit_status(u.unit_id, "unread")
        result = self.answer_candidates(len(tried) + ANSWER_CONVS)
        self.store.put("answer_total", max(len(result.ranked), int(self.store.get("answer_total") or 0)))
        self.store.put(NEWEST, bool(self.store.get(NEWEST)) and _stand_ins(result.ranked))
        rest = [r for r in result.ranked if r.conv not in tried][:ANSWER_CONVS]
        used = sum(u.est_tokens for u in self.store.units("unread"))
        kept = self.answer_units(rest, self.answer_budget(), used)
        self.store.save_ranked(kept)
        sent = self.store.units("unread")
        if sent:
            self.set_state("reading", LABEL_ANSWERING, **self.progress())
            self.answer_call(sent, earlier=before)
        return kept, sent

    def answer_candidates(self, limit: int):
        """The conversations a written answer reads, best first. In depth: every match, then every other
        conversation of the mailbox (funnel.all_conversations)."""
        plan = self.plan
        asked = str(self.store.get("asked_about") or "")
        named = bool(asked or plan.person or plan.company) or any("@" in w for w in funnel.answer_words(plan))
        deep = self.deep()
        result = funnel.top_conversations(self.conn, plan, limit=10 ** 6 if deep else limit, fallback=not named,
                                          exact=frozenset({asked} if asked else ()),
                                          question=str(self.store.get("request", "") or ""))
        if deep:
            more = funnel.all_conversations(self.conn, exclude={r.conv for r in result.ranked})
            base = len(result.ranked)
            for i, r in enumerate(more, 1):
                r.rank = base + i
            result.ranked += more
        return result

    def answer_room(self) -> tuple[int, int]:
        """(tokens one answer request may hold, its answer room): bigger on a paid plan. The settings' sizes, not
        the reading batches a paid plan grows (limits): a written answer is no longer for them."""
        base = getattr(self, "_base_limits", None) or self.limits
        room = askread.max_output(base, getattr(self.provider, "output_cap", None))
        total = max(base.max_request_tokens, ANSWER_PAID_REQUEST) if self._paid() else base.max_request_tokens
        return total, room

    def answer_search(self) -> None:
        """The best conversations, cut into units, as many as fit in one request (the rest are not kept)."""
        plan = self.plan
        self.store.clear_search()
        # someone, an address or a company that no email names: no stand-in emails, the answer says so
        result = self.answer_candidates(ANSWER_CONVS)
        kept = []
        # every matching conversation is counted, so the answer says how many it read of how many ("read more")
        self.store.put("answer_total", len(result.ranked))
        self.store.put(NEWEST, _stand_ins(result.ranked))
        if not self.store.units():      # a search cut short after its units were kept keeps them
            # In depth: whole conversations, every part kept, until the first round is full (deep_units)
            kept = self.answer_units(result.ranked if self.deep() else result.ranked[:ANSWER_CONVS],
                                     self.answer_budget())
            self.store.save_ranked(kept)
        for st in result.stages:
            self.store.save_stage(st["n"], st["name"], st["label"], len(kept) or st["count"])
        self.store.put("cap", ANSWER_CONVS)
        self.store.put("matched", result.matched)
        self.store.put("set_aside", 0)
        chips = askplan.chips(plan, stages=result.stages, piles=[])
        self.store.put("understood", chips)
        self.store.put("searched", {"answer": True, "convs": len(kept)})
        self.store.event("understood")
        for st in result.stages:
            self.store.event("stage", n=st["n"], name=st["name"], count=len(kept))
        log.info("ask %s answer search: %d items, %d conversations sent", self.tag, result.matched, len(kept))

    def answer_call(self, sent: list[Unit], earlier: dict | None = None) -> None:
        """One ANSWER call over these units; the answer, its quoted emails (as rows) and the units' status.
        earlier: the answer so far ("read more"), which the AI is given and the new answer is merged with."""
        request = str(self.store.get("request", "") or "")
        earlier = earlier if isinstance(earlier, dict) and earlier.get("text") and not earlier.get("failed") else None
        owner = indexdb.owner(self.conn).get("email") or ""
        _, room = self.answer_room()
        data: dict | None = None
        todo = list(sent)
        deep = self.deep()
        for _ in range(3):
            unit_dicts = [askread._unit_dict(self.store, u) for u in todo]
            if deep:
                self.deep_titles(self.store, todo, unit_dicts)
            system, schema = prompts.ANSWER_SYSTEM, prompts.answer_schema()
            user = prompts.answer_user(request, self.today, unit_dicts, owner,
                                       earlier=str(earlier.get("text") or "") if earlier else "",
                                       chat=self.deep_chat())
            req = ChatRequest(purpose="answer", system=system, user=user, schema_name="answer", schema=schema,
                              max_output_tokens=room, effort="low",
                              est_input_tokens=llm.estimate_tokens(system + user + json.dumps(schema)))
            try:
                try:
                    data = self.call(req).data
                finally:
                    self.limiter.release_probe()
                break
            except BadOutput as e:
                log.info("ask %s answer bad output", self.tag)
                if isinstance(e.draft, dict):
                    data = e.draft
                    break
            except (OutputTruncated, RequestTooLarge) as e:
                log.info("ask %s answer %s with %d units", self.tag, e.code, len(todo))
                if len(todo) > 1:
                    todo = todo[:max(1, len(todo) // 2)]
            except Refused:
                break
        data = data if isinstance(data, dict) else {}
        sent_ids = {b.block_id: b.item_id for u in todo for b in self.store.blocks(u.unit_id)}
        text = data.get("answer") if isinstance(data.get("answer"), str) else ""
        # the AI's answer is kept whole, as written: never cut, its line breaks and indents kept (the owner)
        text = text.replace("\r\n", "\n").strip()
        failed = not text                     # refused, cut off or unreadable: said so, not "answered"
        text = text or NO_ANSWER
        parts, cited = [], []
        for p in (data.get("points") if isinstance(data.get("points"), list) else []):
            if not isinstance(p, dict) or not isinstance(p.get("text"), str) or not p["text"].strip():
                continue
            ids = [sent_ids[c] for c in (p.get("cites") or []) if isinstance(c, str) and sent_ids.get(c) is not None]
            ids = list(dict.fromkeys(ids))
            if not ids:
                continue                       # a fact no sent email shows is left out (never shown as found)
            parts.append({"text": p["text"].strip(), "src": [{"item_id": i} for i in ids[:10]]})
            cited += ids
        shown = list(dict.fromkeys(cited)) or sorted({i for i in sent_ids.values() if i is not None})
        if not cited and (self.newest() or (deep and earlier is not None)):
            # the newest conversations stood in for words no email holds: none of their emails is shown as
            # the answer's, unless the AI quoted it. In depth: a later round's emails are the answer's only
            # when the AI quoted them
            shown = []
        if earlier is not None:
            if failed:          # the next conversations gave no answer: the answer stays as it was
                text, parts, shown = str(earlier["text"]), list(earlier.get("parts") or []), []
            else:
                parts = _merged_points(list(earlier.get("parts") or []), parts)
            shown = list(dict.fromkeys([*(earlier.get("items") or _part_items(earlier)), *shown]))
        rows, metas = mails.rows_for_items(self.conn, shown, tz_min=textutil.tz_minutes(self.store.get("tz_min")))
        for r, rid in zip(rows, self.store.row_ids_for([[r.row_key] for r in rows]), strict=True):
            r.row_id = rid
        self.store.replace_rows(rows, [])
        self.store.add_items_meta(metas)
        self.store.put("columns", self.plan.columns)
        read = {t.unit_id for t in todo}
        tries = dict(self.store.get(DEEP_TRIES) or {}) if deep else {}
        for u in self.store.units():
            if u.unit_id in read:
                if deep:
                    # In depth: a part with no answer is sent again in a later round (MAX_PART_TRIES times)
                    if failed:
                        tries[u.unit_id] = int(tries.get(u.unit_id) or 0) + 1
                    self.store.set_unit_status(u.unit_id, "failed" if failed else "read")
                else:
                    # the next conversations of "read more" that gave no answer are not read: tried again next time
                    self.store.set_unit_status(u.unit_id, "failed" if earlier is not None and failed else "read")
            elif u.status == "unread" and not deep:     # dropped to fit the request: not read, and said so
                self.store.set_unit_status(u.unit_id, "failed")
            # In depth: a part dropped to fit (or not sent this round) stays unread and goes in the next round
        if deep and failed:
            self.store.put(DEEP_TRIES, tries)
        # counted as sets over every round: a conversation sent again is never counted twice (never 160 of 142)
        done = self.store.units("read")
        quoted = {s["item_id"] for p in parts for s in (p.get("src") or []) if isinstance(s, dict)
                  and isinstance(s.get("item_id"), int)}
        answer = {"text": text, "parts": parts, "convs": len({u.conv for u in done}),
                  "emails": len({i for u in done for i in u.item_ids}), "quoted": len(quoted),
                  "failed": failed, "items": shown}
        if earlier is not None:
            answer.update(failed=False, failed_more=failed)
        self.store.put("answer", answer)

    # ------------------------------------------------------------------ step 3: person timeline
    def timeline_step(self) -> None:
        if self.plan.route != "person" or self.store.get("timeline") is not None:
            return
        timeline, metas = people.person_timeline(self.conn, self.who,
                                                 tz_min=textutil.tz_minutes(self.store.get("tz_min")))
        self.store.add_items_meta(metas)
        self.store.put("timeline", timeline)
        self.store.event("timeline", count=len(timeline))
        self.checkpoint()

    # ------------------------------------------------------------------ step 4: search
    def search_step(self) -> None:
        if self.store.get("searched") is not None:
            return
        plan = self.plan
        self.set_state("searching", LABEL_SEARCHING)
        self.store.clear_search()
        if plan.route == "person":
            who = {**(self.who or {}), "date_from": plan.date_from, "date_to": plan.date_to,
                   "date_meaning": plan.date_meaning}
            result = funnel.person_convs(self.conn, who)
            cap = self.limits.person_max_units
            # Conversations tied to the person by more than a name: a namesake's rows are told apart by them.
            self.store.put("person_convs", people.person_convs(self.conn, self.who or {}))
        else:
            result = funnel.run(self.conn, plan)
            cap = self.limits.max_units
            if self.deep():
                # In depth: after the conversations the search found, every other conversation of the mailbox
                # (bulk and machine-sent mail last), with no cap; the answer reads them all.
                more = funnel.all_conversations(self.conn, exclude={r.conv for r in result.ranked})
                base = len(result.ranked)
                for i, r in enumerate(more, 1):
                    r.rank = base + i
                result.ranked += more
                cap = len(result.ranked)
        for s in result.stages:
            self.store.save_stage(s["n"], s["name"], s["label"], s["count"])
        for p in result.piles:
            self.store.save_pile(p["name"], p["label"], p["count"], p.get("sample") or [])
        for i, r in enumerate(result.ranked):
            r.status = "queued" if i < cap else "over_cap"
        self.store.save_ranked(result.ranked)
        self.save_links(result.links)
        self.store.put("cap", cap)
        self.store.put("matched", result.matched)
        self.store.put("set_aside", result.set_aside)
        chips = askplan.chips(plan, stages=result.stages, piles=result.piles,
                              also_found=self.store.get("also_found"))
        self.store.put("understood", chips)
        self.store.put("searched", _searched(plan, len(result.ranked)))
        # the line said next names what was searched for ("3 emails mention Java, but none was left to read"): it
        # is kept in ask.db before the events that make the page read it; state.json and events.jsonl get the same
        # line with counts only ("3 emails matched, but none was left to read")
        if result.ranked:
            counts = (result.matched, result.set_aside, len(result.ranked), cap)
            label, said = self.searching_label(*counts, words=False), self.searching_label(*counts)
        else:
            label = self.empty_label(result.matched, result.piles, words=False)
            said = self.empty_label(result.matched, result.piles)
            self.store.put("empty_label", said)
        self.store.put("label_words", {"label": label, "text": said})
        # the chips and stage words ("Words: invoice", "emails mention Java") are the question's: they are kept
        # in ask.db, which the page reads on this event; events.jsonl says only that they changed (and how many)
        self.store.event("understood")
        for s in result.stages:
            self.store.event("stage", n=s["n"], name=s["name"], count=s["count"])
        log.info("ask %s searched: %d items, %d set aside, %d conversations", self.tag, result.matched,
                 result.set_aside, len(result.ranked))
        if not result.ranked:
            table.rebuild(self.store)
            self.set_state("done", label, **self.progress())
            self.store.event("done", label=label)
            raise _Exit(EXIT_DONE)
        self.set_state("searching", label, **self.progress())
        self.checkpoint()

    def save_links(self, links) -> None:
        if not links:
            return
        self.store.add_links(links)
        self.store.add_facts(verify.code_facts(links, self.round))
        self.store.add_items_meta(units.item_metas(self.conn, [lk.item_id for lk in links]))

    def searching_label(self, matched: int, set_aside: int, convs: int, cap: int, *, words: bool = True) -> str:
        """words=False: the same line without what was searched for or whom ("Searching… 95 emails matched ·
        …"), for state.json and events.jsonl, which hold no word of the question."""
        if self.plan.route == "person":
            who = self.plan.person if words else "this person"
            return f"Searching… {_n(matched)} emails with {who} · narrowed to {_n(convs)} conversations"
        found = f"mention {askplan.what_text(self.plan)}" if words else "matched"
        label = (f"Searching… {_n(matched)} emails {found} · {_n(set_aside)} hotlists and mass emails set "
                 f"aside · narrowed to {_n(convs)} conversations")
        if convs > cap:
            label += f"; reading the best {_n(cap)}"
        return label

    def empty_label(self, matched: int = 0, piles: list[dict] | None = None, *, words: bool = True) -> str:
        """words=False: the same line without what was searched for or whom ("3 emails matched, but none was left
        to read: 1 conversation outside the dates."), for state.json and events.jsonl."""
        if self.plan.route == "person":
            return f"No conversations with {self.plan.person if words else 'this person'} were found to read."
        what = askplan.what_text(self.plan)
        if not matched:
            return (f"No emails {f'mention {what}' if words else 'matched'} (subjects, bodies and attachments "
                    "searched).")
        # Emails did match, but the search set every conversation aside (dates, client, events, mass mail):
        # never "no emails mention" then; say what set them aside, with the counts the chips show.
        aside = "; ".join(f"{_n(p['count'])} {p['label'] if words else _pile_words(p)}"
                          for p in piles or [] if p.get("count"))
        found = f"mention{'s' if int(matched) == 1 else ''} {what}" if words else "matched"
        label = f"{_count(matched, 'email')} {found}, but none was left to read{': ' + aside if aside else ''}."
        if "submitted" not in self.plan.events and any(p.get("name") == "no_event_words" and p.get("count")
                                                       for p in piles or []):
            label += " Say \"include submissions\" to widen."
        if any(p.get("name") == "event_not_near" and p.get("count") for p in piles or []):
            label += " Widen the dates to read the conversations whose emails about it are further away."
        return label

    # ------------------------------------------------------------------ step 5: waves of units
    def wave(self) -> bool:
        """Cuts the next wave of queued conversations into units and queues their extract tasks."""
        if self.store.get("stopped") or self.store.pending_count(("extract",)) > 0:
            return False
        queued = self.store.ranked("queued", limit=self.limits.wave)
        if not queued:
            return False
        if self.sent is None:
            self.sent = units.sent_keys_from_blocks(self.store.blocks_of_kind(("att_header", "tracker_row")))
        ids = self.store.next_ids()
        left: dict = {}
        new_units, blocks, metas = units.build_units(
            self.conn, self.session_dir / "blobs", queued, self.plan, self.masker,
            unit_tokens=self.limits.unit_tokens, resume_tokens=self.limits.resume_tokens,
            cpt=self.ledger.chars_per_token(), start_unit=ids["unit"], start_e=ids["e"], start_a=ids["a"],
            sent=self.sent, left_out=left, deep=self.deep())
        self.store.add_units(new_units, blocks, metas)
        keep_left_out(self.store, left, [u.unit_id for u in new_units])
        self.note_namesakes(new_units)
        self.store.set_ranked_status([r.conv for r in queued], "unit")
        self.queue_extracts(new_units)
        self.store.event("units", total=sum(self.store.unit_counts().values()))
        log.info("ask %s wave: %d conversations, %d units", self.tag, len(queued), len(new_units))
        return True

    def note_namesakes(self, new_units) -> None:
        """Names the pre-index found shared by two or more people, among the candidates of these units: the
        table never folds a mention by name only into one of them (table._identities)."""
        cids = sorted({c for u in new_units for c in u.cids or [] if c is not None})
        if not cids:
            return
        keys = set(self.store.get("namesakes", []) or [])
        try:
            for i in range(0, len(cids), 500):
                chunk = cids[i:i + 500]
                keys |= {r[0] for r in self.conn.execute(
                    f"SELECT name_key FROM ix.candidates WHERE ambiguous = 1 AND cid IN ({','.join('?' * len(chunk))})",
                    chunk) if r[0]}
        except sqlite3.Error:
            return
        if keys:
            self.store.put("namesakes", sorted(keys))

    def queue_extracts(self, new_units) -> None:
        by_id = {u.unit_id: u for u in new_units}
        for batch in askread.make_batches(new_units, data_budget=self.limits.data_tokens,
                                          per_call=self.limits.units_per_call):
            rank = min((by_id[u].rank for u in batch if u in by_id), default=0)
            self.store.add_task("extract", list(batch), [], {}, max(0, int(rank)))

    def repair(self) -> bool:
        """Puts right what an interrupted round can leave behind: units of failed tasks are marked failed,
        conversations already cut into units are marked so, and unread units that no task covers get one.
        Returns True when it queued new tasks."""
        covered: set[str] = set()
        for t in self.store.tasks(kinds=("extract",)):
            if t.status == "failed":
                for u in self.store.units_by_id(t.unit_ids):
                    if u.status == "unread":
                        self.store.set_unit_status(u.unit_id, "failed")
            elif t.status in ("pending", "running", "held"):
                covered.update(t.unit_ids)
        with_units = {u.conv for u in self.store.units()}
        stray = [r.conv for r in self.store.ranked("queued") if r.conv in with_units]
        self.store.set_ranked_status(stray, "unit")
        if self.store.get("stopped"):
            return False
        orphans = [u for u in self.store.units("unread") if u.unit_id not in covered]
        for u in orphans:
            if u.unit_id in self.requeued:      # a task already covered it this round and left it unread
                self.store.set_unit_status(u.unit_id, "failed")
        orphans = [u for u in orphans if u.unit_id not in self.requeued]
        self.requeued.update(u.unit_id for u in orphans)
        if orphans:
            self.queue_extracts(orphans)
        return bool(orphans)

    # ------------------------------------------------------------------ step 6: the task loop
    def task_loop(self) -> int:
        self.repair()
        self.set_state("reading", self.reading_label(), **self.progress())
        while True:
            self.checkpoint()
            self.wave()
            task = self.store.next_task()
            if task is None:
                if self.repair():
                    continue
                return self.finish()
            self.current = task
            self.answered = False
            self.send_ahead(task)
            self.dispatch(task)
            self.current = None
            self.after_task()

    def dispatch(self, task: Task) -> None:
        """Runs one task. The day's probe, when it is in use, covers the whole task: its own resends go under it
        and the next task waits for the next probe."""
        try:
            self._dispatch(task)
        finally:
            self.limiter.release_probe()

    def _dispatch(self, task: Task) -> None:
        try:
            if task.kind == "extract":
                ctx = verify.context(self.store, self.conn, self.store.units_by_id(task.unit_ids), self.plan)
                askread.read_batch(self.store, task, self.plan, self.call, ctx, self.round, self.limits,
                                   lambda: getattr(self.provider, "output_cap", None),
                                   ready=self.ahead.ready(task.task_id) if self.ahead is not None else None)
            elif task.kind == "refine":
                refine.run_ai_refine(self.store, task, self.call, self.plan)
            elif task.kind == "ops":
                ids = refine.enqueue_ai_ops(self.store, list(task.payload.get("ops") or []), self.plan, self.limits)
                self.check_new_column(task, ids)
            elif task.kind == "replan":
                self.replan(task)
            elif task.kind == "read_more":
                self.read_more(task)
            else:
                self.store.finish_task(task.task_id, "failed", "unknown task")
                return
        except (Refused, BadOutput, OutputTruncated, RequestTooLarge) as e:
            self.task_failed(task, REFUSED_NOTE if isinstance(e, Refused) else e.code)
            return
        current = self.store.task(task.task_id)
        if current is not None and current.status == "running":
            self.store.finish_task(task.task_id, "done")

    def send_ahead(self, task: Task) -> None:
        """On a paid plan, sends the next reading calls while this task's call is out: config.AI_CONCURRENCY at
        once. Never on the free plan (one call a minute is its pace), near a daily limit the owner set, or close
        to the session's deadline (an answer that comes back after the round ends is paid for and lost)."""
        if task.kind != "extract" or self.provider is None:
            return
        if self.ahead is None:
            n = int(config.AI_CONCURRENCY)
            if n < 2 or not self._paid() or self._capped():
                return
            self.ahead = _Ahead(self, n)
        elif not self._paid() or self._capped():
            return          # the plan turned free (or a cap is near) during the ask: one call at a time again
        if self.clock() < self.deadline - AHEAD_MARGIN:
            self.ahead.fill(task.task_id)

    def parallel(self) -> int:
        """Reading calls out at once: config.AI_CONCURRENCY on a paid plan, else one."""
        return max(1, int(config.AI_CONCURRENCY)) if self._paid() and not self._capped() else 1

    def _capped(self) -> bool:
        """A daily limit the site's owner set on a paid plan (the limiter's daily_cap)."""
        cap = getattr(self.limiter, "daily_cap", None)
        return bool(cap() if callable(cap) else cap)

    def task_failed(self, task: Task, note: str) -> None:
        self.store.finish_task(task.task_id, "failed", note)
        if task.kind == "extract":
            for u in self.store.units_by_id(task.unit_ids):
                if u.status == "unread":
                    self.store.set_unit_status(u.unit_id, "failed")
        if note == REFUSED_NOTE:
            notes = list(self.store.get("batch_notes", []) or [])
            notes.append({"task_id": task.task_id, "units": list(task.unit_ids), "about": "", "reason": REFUSED_NOTE})
            self.store.put("batch_notes", notes[-500:])
        log.info("ask %s task %s failed: %s", self.tag, task.kind, note if note != REFUSED_NOTE else "refused")

    def mailbox_contacts(self) -> None:
        """Each candidate the rows name gets their own email address and phone from the mailbox itself, with
        no AI: the address they write from (or are written to), the phone in their signature, and the contacts
        at the top of their resume, when exactly one person in the mailbox has that name. Each name is looked
        up once per ask; a name the AI gives later is looked up after the batch that gave it."""
        if self.conn is None or self.plan is None or (self.plan.row_kind or "candidate") != "candidate":
            return
        done = set(self.store.get("mbx_keys", []) or [])
        read: dict[str, list[int]] = dict(self.store.get("mbx_items", {}) or {})
        names: dict[str, str] = {}
        items: dict[str, set[int]] = {}
        for f in self.store.facts(verdicts=verify.VERIFIED):
            if f.origin == "ai" and f.field == "candidate_name" and f.row_key:
                names.setdefault(f.row_key, f.about or f.value)
                if f.item_id is not None:
                    items.setdefault(f.row_key, set()).add(int(f.item_id))
        wanted = {k: v for k, v in names.items() if k not in done}
        grown = {k: (names[k], ids) for k, ids in items.items() if ids - set(read.get(k, []))}
        if not wanted and not grown:
            return
        try:
            if self.mbx_dir is None:
                self.mbx_dir = verify.mailbox_directory(self.conn)
            facts = verify.mailbox_facts(self.conn, self.mbx_dir, wanted, self.round)
            facts += verify.conversation_facts(self.conn, grown, set(names), self.round)
        except sqlite3.Error as e:      # an index without these tables: the AI's own values still stand
            log.info("ask %s mailbox contacts skipped: %s", self.tag, type(e).__name__)
            return
        have = {(f.row_key, f.field, f.value_norm, f.origin) for f in self.store.facts(verdicts=("ok",))
                if f.origin == "mailbox"}
        facts = [f for f in facts if (f.row_key, f.field, f.value_norm, f.origin) not in have]
        if facts:
            self.store.add_facts(facts)
            self.store.add_items_meta(units.item_metas(self.conn, [f.item_id for f in facts
                                                                   if f.item_id is not None]))
        read.update({k: sorted(ids) for k, (_, ids) in grown.items()})
        self.store.put("mbx_keys", sorted(done | set(wanted)))
        self.store.put("mbx_items", read)

    def after_task(self) -> None:
        self.mailbox_contacts()
        rev = table.rebuild(self.store)
        if self.plan.route == "person":
            try:
                rows = table.materialize(self.store, self.store.current_v(), "answer", limit=200).get("rows", [])
                self.store.put("summary", people.template_summary(rows, self.store.get("timeline") or [],
                                                                  self.who or {}))
            except Exception as e:      # the summary is a nicety; the table is what matters
                log.info("ask %s summary skipped: %s", self.tag, type(e).__name__)
        prog = self.progress()
        self.store.event("batch", done=prog["done"], total=prog["total"], rows=prog["rows"])
        self.store.event("rows", rows_rev=rev, rows=prog["rows"], review=prog["review"], outside=prog["outside"])
        self.set_state("reading", self.reading_label(prog), **prog)

    # ------------------------------------------------------------------ follow-up tasks
    def replan(self, task: Task) -> None:
        """Searches again with widened filters; conversations not ranked before are added (cap applies)."""
        if self.plan.route != "person":
            wide = _widened(self.plan, task.payload.get("filters") or {})
            known = {r.conv for r in self.store.ranked()}
            result = funnel.run(self.conn, wide, exclude_convs=known)
            rc = self.store.ranked_counts()
            room = max(0, int(self.store.get("cap", self.limits.max_units) or 0) - rc["queued"] - rc["unit"])
            base = self.store.max_rank()
            for i, r in enumerate(result.ranked):
                r.rank = base + i + 1
                r.status = "queued" if i < room else "over_cap"
            self.store.save_ranked(result.ranked)
            self.save_links(result.links)
            if result.ranked:
                # "3 emails mention Guidewire, but none was left to read" was said of the search before: now
                # there is more to read, so it is no longer true (even if this round stops before reading it)
                self.store.put("empty_label", None)
                self.store.put("label_words", None)
            searched = dict(self.store.get("searched") or {})
            self.store.put("searched", _merge_searched(searched, wide, len(result.ranked)))
            label = "more conversations after your change"
            self.store.save_stage(8, "widened", label, len(result.ranked))
            self.store.event("stage", n=8, name="widened", count=len(result.ranked))
            self.store.finish_task(task.task_id, "done")
            # Start covered what was estimated then, not every read a typed change adds ("show every year"): a big
            # new batch shows its cost first too; a small one ("and 2023 too") reads on at once
            self.check_widened([r for r in result.ranked if r.status == "queued"])
            return
        self.store.finish_task(task.task_id, "done")

    def check_widened(self, convs: list, **extra) -> None:
        """The conversations a typed change queued: read at once, unless they make a big read (big_read)."""
        if not convs or self.deep():
            return
        room = self.read_room()
        if len(convs) < BIG_READ_MIN and (room is None or len(convs) < FREE_ESTIMATE_MIN):
            return
        est = self.estimate(convs, answer=False, tried=set())
        if self.big_read(len(convs), est, room):
            self.wait_for_start(est, room, widen=True, **extra)

    def check_new_column(self, task: Task, ids: list[int]) -> None:
        """A column a typed change adds ("add their visa status") is filled by reading again every conversation
        that gave rows: a big read shows its cost first, as a widened search does (In depth too, which reads them
        again), and its reading waits for Start, held (sessions.continue_ask releases it), never begun unasked
        until the share runs out part-way (r4-product-3)."""
        if not ids:
            return
        new = set(ids)
        unit_ids = list(dict.fromkeys(u for t in self.store.tasks(kinds=("extract",)) if t.task_id in new
                                      for u in t.unit_ids))
        convs = {u.conv for u in self.store.units_by_id(unit_ids)}
        ranked = [r for r in self.store.ranked() if r.conv in convs]
        room = self.read_room()
        if not ranked or (len(ranked) < BIG_READ_MIN and (room is None or len(ranked) < FREE_ESTIMATE_MIN)):
            return
        est = self.estimate(ranked, answer=False, tried=set())
        if not self.big_read(len(ranked), est, room):
            return
        self.store.hold_pending(("extract",))
        self.store.finish_task(task.task_id, "done")       # the column is added: Start reads, never adds it again
        self.wait_for_start(est, room, widen=True, column=True)

    def read_more(self, task: Task) -> None:
        try:
            n = int(task.payload.get("n") or refine.READ_MORE_DEFAULT)
        except (TypeError, ValueError):
            n = refine.READ_MORE_DEFAULT
        n = max(1, min(n, refine.READ_MORE_MAX))
        self.store.put("cap", int(self.store.get("cap", self.limits.max_units) or 0) + n)
        more = self.store.ranked("over_cap", limit=n)
        self.store.set_ranked_status([r.conv for r in more], "queued")
        if self.store.get("stopped"):
            self.store.put("stopped", False)
            self.store.release_held()
        self.store.finish_task(task.task_id, "done")
        # "read the rest" reads what Start never covered: a big read (hundreds of conversations, or on the free
        # plan more than today's allowance or this browser's share holds) shows its cost first, as a widened
        # search does. The task is done first, so Start never runs it (and adds to the cap) twice.
        self.check_widened(more, more=True)

    # ------------------------------------------------------------------ steps 7-10: endings
    def quota_cause(self, source: str | None = None) -> str:
        """Why the day's allowance stops an ask: "free" (the free plan's), "cap" (this site's own daily limit on
        a paid plan: the limiter's ledger says so) or "service" (the AI service's daily limit on a paid plan)."""
        if not self._paid():
            return "free"
        if source == "ledger" and self.limiter is not None and self.limiter.daily_cap:
            return "cap"
        return "service"

    def pause(self, why: str, resume_at: float, source: str | None = None) -> int:
        if self.answered:
            # The service already answered this task (perhaps cut off): the attempt counts. The task stays
            # running; the next round's reset_running puts it back, or retires it after MAX_TASK_ATTEMPTS.
            self.current = None
        self.requeue()
        resume_at = float(resume_at or 0) or (self.clock() + 600)
        if resume_at >= self.deadline - SAFETY_MARGIN_S:
            cause = self.quota_cause(source)
            self.partial({"free": WHY_QUOTA, "cap": WHY_CAP, "service": WHY_LIMIT}[cause] if why == "quota"
                         else WHY_DEADLINE)
            return EXIT_DONE
        if why == "quota":
            # the panel fills {time} and {d} from resume_at, live
            cause = self.quota_cause(source)
            label = {"free": LABEL_PAUSED_QUOTA, "cap": LABEL_PAUSED_CAP, "service": LABEL_PAUSED_LIMIT}[cause]
        else:
            cause = None
            label = LABEL_PAUSED_OFFLINE if why == "offline" else LABEL_PAUSED_BUSY
        if self.narrowing:              # nothing is shown below until the list is narrowed
            label = label.replace(KEEP_OPEN_BELOW, " Keep this tab open.")
        self.set_state("paused", label, why=why, cause=cause, resume_at=resume_at, note=None, **self.progress())
        self.store.event("paused", resume_at=resume_at, why=why, label=label)
        log.info("ask %s paused (%s) for %d s", self.tag, why, int(resume_at - self.clock()))
        return EXIT_PAUSED

    def finish(self) -> int:
        """No task is left. Done only when every matched conversation was read."""
        prog = self.progress()
        if self.store.get("stopped"):
            self.partial(WHY_STOPPED)
            return EXIT_DONE
        rc, uc, cp = self.store.ranked_counts(), self.store.unit_counts(), self.store.conv_progress()
        if rc["queued"] == 0 and rc["over_cap"] == 0 and uc["unread"] == 0 and uc["failed"] == 0:
            label = _with_left_out(self.store, done_label(rc["all"], prog["rows"], prog["review"]))
            empty = None
            if not prog["rows"] and prog["outside"]:
                # Something was found, but your filter (dates, client, skill or event) set it aside: say so,
                # never "none showed a placement".
                out = prog["outside"]
                empty = (f"Read {_count(rc['all'], 'conversation')}; {_count(out, 'row')} found "
                         f"{'is' if out == 1 else 'are'} outside your filter. Open “Outside your filter” "
                         "to see why.")
            elif not prog["rows"]:
                noun = _event_noun(self.plan.events)
                empty = f"Read {_count(rc['all'], 'conversation')}; none showed {_a(noun)} {noun}."
                if "submitted" not in self.plan.events:
                    empty += " Say \"include submissions\" to widen."
            self.store.put("empty_label", empty)
            self.store.put("count_by", self.count_by() if prog["rows"] else None)
            self.set_state("done", label, why=None, resume_at=None, note=None, **prog)
            self.store.event("done", label=label, empty=empty)
            return EXIT_DONE
        whys = []
        if rc["over_cap"]:
            whys.append(f"Matched {_n(rc['all'])} conversations; the limit is {_n(self.store.get('cap', 0))}. "
                        "Say \"read more\" or add dates or a client.")
        failed = cp["failed"] + (rc["unit"] - cp["done"])     # the second part: unread units no task covers
        if failed:
            whys.append(f"{_n(failed)} could not be read.")
        self.partial(" ".join(whys) or WHY_STOPPED)
        return EXIT_DONE

    def count_by(self) -> str | None:
        """ "how many placements, by client": the rows found, counted by that column ("12 placements by Client:
        Northwind 5, Contoso 4, …"), worked out here from the table itself, with no AI. None for other questions."""
        try:
            v = self.store.current_v()
            by = refine.parse_count_by(str(self.store.get("request") or ""), table.columns(self.store, v),
                                       question=True)
            if by is None:
                return None
            return table.count_by_text(self.store, v, by["col"], noun=_event_nouns(self.plan), period=by["period"])
        except Exception as e:
            log.info("ask %s count by unavailable: %s", self.tag, type(e).__name__)
            return None

    # ------------------------------------------------------------------ counts and labels
    def progress(self) -> dict:
        rc, cp = self.store.ranked_counts(), self.store.conv_progress()
        try:
            counts = table.counts(self.store, self.store.current_v())
        except Exception as e:
            log.info("ask %s counts unavailable: %s", self.tag, type(e).__name__)
            counts = {}
        return {"matched": int(self.store.get("matched", 0) or 0), "set_aside": int(self.store.get("set_aside", 0) or 0),
                "convs": rc["all"], "cap": int(self.store.get("cap", 0) or 0), "cap_hit": rc["over_cap"] > 0,
                "done": cp["done"], "total": rc["queued"] + rc["unit"], "rows": int(counts.get("answer", 0) or 0),
                "review": int(counts.get("review", 0) or 0), "outside": int(counts.get("outside", 0) or 0),
                "unread": int(counts.get("unread", 0) or 0), "eta_s": self.eta()[0],
                "tokens": self._tokens_sent(),
                "plan": self.limiter.plan() if self.limiter is not None else None,
                "daily_cap": bool(self.limiter is not None and self.limiter.daily_cap)}

    def _tokens_sent(self) -> int:
        """Tokens this question has sent to and received from the AI service so far (the chat shows them)."""
        try:
            return int((self.store.usage_totals() or {}).get("tokens") or 0)
        except Exception as e:
            log.info("ask %s usage unavailable: %s", self.tag, type(e).__name__)
            return 0

    def eta(self) -> tuple[int, bool]:
        """(seconds left, whether the tokens still to spend are more than the daily allowance left).

        Calls are counted as the job makes them: queue_extracts groups whole units by email text and units a
        call, and askread splits a group whose expected answer would not fit the answer room, never a unit. The
        unread units count as they are; each queued conversation as the mean built conversation (its units, email
        text and emails). A call goes only when the minute's tokens so far plus its reservation (its own prompt
        and the whole answer room) fit in the minute's share, so that sets the pace: usually one call a minute
        on the free plan."""
        unread = self.store.units("unread")
        built = self.store.units()
        queued = self.store.ranked_counts()["queued"]
        if not unread and not queued:
            return 0, False
        rate = askread.answer_rate(self.store)
        room = askread.max_output(self.limits, getattr(self.provider, "output_cap", None))
        calls = self._calls(unread, rate, room)               # (prompt, spent) a call
        if queued:
            convs_built = len({u.conv for u in built})
            per_conv = len(built) / convs_built if built else 1
            emails = sum(askread.unit_weight(u) for u in built) / len(built) if built else TYPICAL_EMAILS
            est = sum(u.est_tokens for u in built) / len(built) if built else TYPICAL_UNIT
            # One wave's units batch the same way every time: count one wave, then repeat it.
            n = max(1, math.ceil(queued * per_conv))
            wave = max(1, min(n, math.ceil(self.limits.wave * per_conv)))
            typical = [Unit(unit_id=f"T{i}", conv="", part=0, rank=0, item_ids=[0] * max(1, round(emails)), blobs=[],
                            est_tokens=round(est), multi_candidate=False, cids=[], match="", title="", first_date="",
                            last_date="", text_sha="") for i in range(wave)]
            calls += self._calls(typical, rate, room) * (n // wave) + self._calls(typical[:n % wave], rate, room)
        # The limits in force: Groq's stated ones once it has answered (the limiter), else the settings.
        budget = MINUTE_SHARE * (self.limiter.tpm if self.limiter is not None else self.limits.tpm)
        minutes, used = 1, 0
        for prompt, spent in calls:
            if used and used + prompt + room > budget:      # this call waits for the next minute
                minutes, used = minutes + 1, 0
            used += spent
        # Calls go one after another: each takes its own time even when the minute's tokens allow more.
        seconds = max(minutes * 60, math.ceil(len(calls) * self.call_seconds() / self.parallel()))
        tokens = sum(spent for _, spent in calls)
        over = False
        if self.limiter is not None and tokens:
            try:
                left = self.limiter.allowance().get("tokens_left")
                over = left is not None and tokens > int(left)       # None: no daily token limit
            except Exception:
                over = False
        return seconds, over

    def call_seconds(self) -> float:
        """Seconds a reading call takes: this ask's own mean once it has a few, else CALL_SECONDS."""
        try:
            measured = self.store.call_seconds("extract")
        except Exception:
            measured = None
        return measured if measured is not None else CALL_SECONDS

    def _calls(self, todo: list[Unit], rate: float, room: int) -> list[tuple[int, float]]:
        """(prompt tokens, tokens spent) of each call that reads `todo`: grouped as queue_extracts does, then
        split as askread does before sending."""
        by_id = {u.unit_id: u for u in todo}
        out = []
        for group in askread.make_batches(todo, data_budget=self.limits.data_tokens,
                                          per_call=self.limits.units_per_call):
            group = [by_id[i] for i in group]
            for batch in askread.make_batches(group, data_budget=self.limits.data_tokens,
                                              per_call=self.limits.units_per_call,
                                              answer_room=room - askread.REASONING_ROOM, answer_rate=rate):
                batch = [by_id[i] for i in batch]
                prompt = CALL_OVERHEAD + sum(u.est_tokens for u in batch)
                out.append((prompt, prompt + sum(askread.unit_weight(u) for u in batch) * rate + CALL_REASONING))
        return out

    def reading_label(self, prog: dict | None = None) -> str:
        prog = prog or self.progress()
        seconds, over = self.eta()
        left = "less than a minute left" if seconds < 60 else f"about {_duration(seconds)} left"
        label = (f"Reading {_n(prog['done'])} of {_count(prog['total'], 'conversation')} · "
                 f"{_count(prog['rows'], 'row')} so far · {left}")
        # On a paid plan only this site's own daily limit can stop an ask for the day (Groq states none).
        return label + ((MAY_PAUSE_CAP if self._paid() else MAY_PAUSE) if over else "")

    def _paid(self) -> bool:
        """Groq's stated limits (or the owner's settings) are above the free plan's."""
        limiter = getattr(self, "limiter", None)
        return bool(limiter is not None and limiter.paid)

    @property
    def limits(self) -> JobLimits:
        """The limits in force: the settings, with bigger reading batches once Groq has said the plan is paid."""
        base = self._base_limits
        if not self._paid():
            return base
        if self._paid_limits is None:
            self._paid_limits = _paid_sizes(base, getattr(self, "limiter", None))
        return self._paid_limits

    @limits.setter
    def limits(self, value: JobLimits) -> None:
        self._base_limits = value
        self._paid_limits = None


class _Locked:
    """The limiter behind one lock, for calls that are out at once: its minute window and ledger counts are not
    thread-safe. sleep, clock and ledger pass through (llm.call sleeps between tries; the ledger locks its file)."""

    _PASS = frozenset({"sleep", "clock", "ledger"})

    def __init__(self, inner: Limiter):
        self._inner = inner
        self._lock = threading.RLock()

    def __getattr__(self, name: str):
        value = getattr(self._inner, name)
        if name in self._PASS or not callable(value):
            return value

        def locked(*args, **kwargs):
            with self._lock:
                return value(*args, **kwargs)
        return locked


def _quiet_wait(seconds: float, why: str) -> None:
    """A call sent ahead waits without a note: the ask's store and state belong to the main thread."""


def _paid_sizes(base: JobLimits, limiter: Limiter | None) -> JobLimits:
    """The reading batches of a paid plan, each size grown only as far as the others allow: a request never holds
    more than the minute's tokens shared by the calls that may be out at once (each ask's calls sent ahead, times
    the asks the server answers at once), its answer room never more than a quarter of it, and its emails always
    fit what is left (PAID_RESERVE, PAID_CPT_MARGIN). A size the owner set stays."""
    owner = base.batch_set
    share = None
    if limiter is not None and limiter.tpm:
        in_flight = max(1, int(config.AI_CONCURRENCY)) * max(1, int(getattr(config, "AI_CHILDREN", 1)))
        share = int(MINUTE_SHARE * limiter.tpm / in_flight)
    request = base.max_request_tokens
    if "max_request_tokens" not in owner:
        request = max(request, min(PAID_BATCH["max_request_tokens"], share or PAID_BATCH["max_request_tokens"]))
    output = base.max_output_tokens
    if "max_output_tokens" not in owner:
        output = max(output, min(PAID_BATCH["max_output_tokens"], request // 4))
    data = base.data_tokens
    if "data_tokens" not in owner:
        data = max(data, min(PAID_BATCH["data_tokens"], int((request - output - PAID_RESERVE) / PAID_CPT_MARGIN)))
    per_call = base.units_per_call
    if "units_per_call" not in owner and data > base.data_tokens:
        per_call = max(per_call, PAID_BATCH["units_per_call"])
    return dataclasses.replace(base, max_request_tokens=request, max_output_tokens=output, data_tokens=data,
                               units_per_call=per_call)


class _Ahead:
    """Reading calls sent ahead on a paid plan. Only the request itself runs on another thread: each task is
    still run, checked and stored on the main thread, in its turn, with the answer that came back for it."""

    def __init__(self, job: "_Job", size: int):
        self.job = job
        self.size = size
        self.limiter = _Locked(job.limiter)
        self.out: dict[int, tuple[ChatRequest, Future, float]] = {}
        self.skip: set[int] = set()         # tasks that would not send their request as it is (a split, done)

    def fill(self, current: int) -> None:
        job = self.job
        room = self.size - 1 - len(self.out)
        if room <= 0:
            return
        cap = getattr(job.provider, "output_cap", None)
        for t in job.store.tasks(status="pending", kinds=("extract",)):
            if room <= 0:
                break
            if t.task_id == current or t.task_id in self.out or t.task_id in self.skip:
                continue
            ctx = verify.context(job.store, job.conn, job.store.units_by_id(t.unit_ids), job.plan)
            req = askread.ready_request(job.store, t, job.plan, ctx, job.limits, cap)
            if req is None:
                self.skip.add(t.task_id)
                continue
            self.out[t.task_id] = (req, self._send(req), time.monotonic())
            room -= 1

    def _send(self, req: ChatRequest) -> Future:
        fut: Future = Future()
        job, limiter = self.job, self.limiter

        def run() -> None:
            if not fut.set_running_or_notify_cancel():
                return
            try:
                fut.set_result(llm.call(job.provider, limiter, req, should_stop=job.should_stop,
                                        on_wait=_quiet_wait))
            except BaseException as e:      # raised again on the main thread, where the task runs
                fut.set_exception(e)
        # A daemon thread: a round that ends (Stop, taking turns) does not wait for an answer it will not use.
        threading.Thread(target=run, name="ask-ahead", daemon=True).start()
        return fut

    def ready(self, task_id: int) -> ChatRequest | None:
        entry = self.out.get(task_id)
        return entry[0] if entry else None

    def take(self, req: ChatRequest) -> tuple[Future, float] | None:
        """The call sent ahead for exactly this request, once: a resend of it goes out as usual."""
        for task_id, (sent, fut, started) in list(self.out.items()):
            if sent is req:
                del self.out[task_id]
                return fut, started
        return None

    def close(self) -> None:
        """Counts what the answers no task used cost (the round ended first); a call still out is not waited for."""
        job = self.job
        model = getattr(job.provider, "model", "") or ""
        for req, fut, started in self.out.values():
            if fut.done() and not fut.cancelled() and fut.exception() is None:
                r = fut.result()
                try:
                    job.store.add_usage(req.purpose, r.model or model, r.usage, r.ms, "ok", job.round)
                except Exception:       # the store may be closed already; the ledger counted it
                    pass
        self.out.clear()


# --------------------------------------------------------------------------------------------- plans

def _searched(plan: Plan, convs: int) -> dict:
    """What the search covered; refine.followup compares a filter change against it to see if it widens."""
    return {"skills": list(plan.skills), "skill_words": list(plan.skill_words), "extra_terms": list(plan.extra_terms),
            "company": plan.company, "events": list(plan.events), "event_filter_required": plan.event_filter_required,
            "date_from": plan.date_from, "date_to": plan.date_to, "date_meaning": plan.date_meaning, "convs": convs}


# A pile of set-aside conversations in words of its own: its label can name what was searched for ("conversations
# mention Java but not Northwind Bank"), which state.json and events.jsonl must not hold.
_PILE_WORDS = {
    "mass": ("hotlist or mass email", "hotlists and mass emails"),
    "no_company": ("conversation that does not mention the client", "conversations that do not mention the client"),
    "outside_dates": ("conversation outside the dates", "conversations outside the dates"),
    "no_event_words": ("conversation that does not mention the event asked about",
                       "conversations that do not mention the event asked about"),
    "event_not_near": ("conversation in the dates with no email about it near it",
                       "conversations in the dates with no email about it near them"),
}


def _pile_words(pile: dict) -> str:
    """'1 conversation outside the dates' without its count: the pile's label with no word of the question."""
    one, many = _PILE_WORDS.get(str(pile.get("name") or ""), ("conversation set aside", "conversations set aside"))
    return one if int(pile.get("count") or 0) == 1 else many


def _merge_searched(old: dict, wide: Plan, added: int) -> dict:
    out = dict(old)
    for key in ("skills", "skill_words", "extra_terms", "events"):
        out[key] = list(dict.fromkeys([*(old.get(key) or []), *getattr(wide, key)]))
    if not wide.company:
        out["company"] = None
    if wide.date_from is None or (old.get("date_from") and wide.date_from < old["date_from"]):
        out["date_from"] = wide.date_from
    if wide.date_to is None or (old.get("date_to") and wide.date_to > old["date_to"]):
        out["date_to"] = wide.date_to
    if not wide.event_filter_required:
        out["event_filter_required"] = False
    out["date_meaning"] = wide.date_meaning
    out["convs"] = int(old.get("convs") or 0) + added
    return out


def _skill_names(values) -> tuple[list[str], list[str]]:
    """set_filters skill values (family ids or plain words) -> (families, plain words)."""
    families, words = [], []
    for v in values or []:
        if not isinstance(v, str) or not v.strip():
            continue
        known = skills.get(v.strip())
        if known is not None:
            if known.family not in families:
                families.append(known.family)
            continue
        f, w = askplan.split_skills([v])
        families += [x for x in f if x not in families]
        words += [x for x in w if x not in words]
    return families, words


def _widened(plan: Plan, filters: dict) -> Plan:
    """The plan with a set_filters change laid over it (None or a missing key = unchanged; an empty string
    for company or a date = removed)."""
    wide = Plan.from_dict(plan.to_dict())
    if filters.get("events"):
        wide.events = [e for e in filters["events"] if isinstance(e, str)]
    if isinstance(filters.get("event_filter_required"), bool):
        wide.event_filter_required = filters["event_filter_required"]
    if filters.get("skills"):
        wide.skills, wide.skill_words = _skill_names(filters["skills"])
    if filters.get("skill_meaning") in ("job", "resume", "any"):
        wide.skill_meaning = filters["skill_meaning"]
    for key in ("date_from", "date_to"):
        if key in filters and filters[key] is not None:
            setattr(wide, key, filters[key] or None)
    if filters.get("date_meaning") in ("event", "email"):
        wide.date_meaning = filters["date_meaning"]
    if "company" in filters and filters["company"] is not None:
        wide.company = filters["company"] or None
    return wide


# --------------------------------------------------------------------------------------------- directory

def _build_directory(store: AskStore, ask_dir: Path, conn, set_state: Callable[..., None] | None = None, *,
                     narrowing: bool = False) -> None:
    """Everyone in the mailbox. narrowing: the AI narrows it next ("everyone except acmetalent"), so it is not
    shown as done yet (list_changes writes done once it is narrowed)."""
    request = str(store.get("request", "") or "")
    plan = store.plan()
    if plan is None or plan.route != "directory":
        plan = askplan.directory_plan(request)
        store.save_plan(plan)
    rows, metas = people.directory_rows(conn)
    seen: dict[str, int] = {}
    for r in rows:
        key = r.row_key or f"row:{len(seen)}"
        seen[key] = seen.get(key, 0) + 1
        r.row_key = key if seen[key] == 1 else f"{key}#{seen[key]}"
    # people.directory_rows has no store, so ids come from here; keyed by row_key they stay the same on a rebuild
    for r, rid in zip(rows, store.row_ids_for([[r.row_key] for r in rows]), strict=True):
        r.row_id = rid
    rev = store.replace_rows(rows, [])
    store.add_items_meta(metas)
    store.put("columns", plan.columns)
    chips = askplan.chips(plan, stages=[], piles=[])
    store.put("understood", chips)
    store.put("searched", {"directory": True})
    n = len(rows)
    label = f"Everyone in this mailbox: {_n(n)} people and companies."
    store.put("list_label", label)
    fields = {"matched": n, "set_aside": 0, "convs": 0, "cap": 0, "cap_hit": False, "done": 0, "total": 0,
              "rows": n, "review": 0, "outside": 0, "unread": 0, "eta_s": 0, "why": None, "resume_at": None,
              "note": None, "error": None, "narrowing": True if narrowing else None}
    state, shown = ("searching", LABEL_NARROWING) if narrowing else ("done", label)
    store.event("understood")
    store.event("rows", rows_rev=rev, rows=n, review=0, outside=0)
    if set_state is not None:
        set_state(state, shown, **fields)
    else:
        AskStore.write_state(ask_dir, state=state, label=shown, **fields)
        store.event("state", state=state, label=shown)
    if not narrowing:
        store.event("done", label=label)


def estimate_label(est: dict) -> str:
    """The state line of an answer whose next step waits for Continue (counts only)."""
    mins = max(1, round(int(est.get("seconds") or 0) / 60))
    return (f"Waiting for Continue: the next step needs about {int(est.get('tokens') or 0):,} tokens (about "
            f"${float(est.get('cost_usd') or 0):.2f}, {mins} min).")


def table_place(text: str, has_table: bool) -> tuple[str, int | None]:
    """An answer's words without askagent.TABLE_MARK, and where its table stood in them: the number of characters
    before its grid (text[:at] is the words above it, text[at:] the words under it). None: it has no table, or the
    mark was left out with what held it (the grid is then shown after the words)."""
    mark = askagent.TABLE_MARK
    if mark not in text:
        return text, None
    before, _, after = text.partition(mark)
    before, after = before.strip(), after.replace(mark, "").strip()
    words = "\n\n".join(x for x in (before, after) if x)
    if not has_table:
        return words, None
    return words, (len(before) + 2 if before and after else len(before))


def split_at_table(answer: dict) -> tuple[str, str] | None:
    """(the words above the grid, the words under it) of an answer the AI looked up whose table stood inside its
    words (table_at), else None (the grid goes after all of them)."""
    text = str((answer or {}).get("text") or "")
    at = (answer or {}).get("table_at")
    if not (answer or {}).get("table") or isinstance(at, bool) or not isinstance(at, int) or not 0 <= at < len(text):
        return None
    return text[:at].strip(), text[at:].strip()


class _TableMarked:
    """An ask's store whose answer holds askagent.TABLE_MARK where its grid stood (split_at_table), for
    earlier_answer: its rows then go there, between the words above the table and the words under it."""

    def __init__(self, store: AskStore):
        self._store = store
        answer = store.get("answer")
        parts = split_at_table(answer) if isinstance(answer, dict) else None
        self._answer = {**answer, "text": f"{parts[0]}\n\n{askagent.TABLE_MARK}\n\n{parts[1]}".strip()} \
            if parts else answer

    def get(self, key, default=None):
        return self._answer if key == "answer" else self._store.get(key, default)

    def __getattr__(self, name):
        return getattr(self._store, name)


_BOLD_CITES = re.compile(r"\*\*([^*\n]*?)((?:\s*\[\d{1,4}\])+)\s*\*\*")


def _cites_out_of_bold(text: str) -> str:
    """"**Rhea Kapoor [1]**" as "**Rhea Kapoor** [1]": a cite inside bold would show as plain text, not as the
    link to its email."""
    return _BOLD_CITES.sub(lambda m: (f"**{m.group(1).rstrip()}**" if m.group(1).strip() else "") + m.group(2),
                           str(text or ""))


_MATCH_LINE = re.compile(r"\A([\d,]+) emails? match")
_RESULT_ID = re.compile(r"(?m)^#(\d+) \| ")          # an email's line in a search RESULT


def _matched_of(steps, used: set[int]) -> int:
    """How many emails match the search the answer's emails came from, when that search showed only some of them
    (0 otherwise): "Answered from 4 of the 28 emails that match". Taken from the search whose pages listed every
    email the answer uses, never from another (a broad first search would give "of 2,000"); the smallest such."""
    if not used or not isinstance(steps, list):
        return 0
    found: dict[str, list] = {}
    for s in steps:
        action = s.get("action") if isinstance(s, dict) else None
        if not isinstance(action, dict) or action.get("tool") != "search" or s.get("note") or s.get("draft"):
            continue
        result = str(s.get("result") or "")
        m = _MATCH_LINE.match(result)
        if not m:
            continue
        key = " ".join(str(action.get("query") or "").lower().split())
        total, ids = found.setdefault(key, [int(m.group(1).replace(",", "")), set()])
        ids |= {int(x) for x in _RESULT_ID.findall(result)}
    totals = [total for total, ids in found.values() if used <= ids and total > len(ids)]
    return min(totals) if totals else 0


EARLIER_TURNS = 200           # the earlier questions of one chat a follow-up is given, at most (fit_earlier fits them)
DEEP_CHAT_SHARE = 4           # In depth: the earlier chat takes at most a quarter of one request (deep_chat)


def _cut_words(text: str, limit: int) -> str:
    """At most `limit` characters, cut after a whole word (never inside a cite or a value), ending with
    askagent.CUT_SHORT when cut: the one mark the next lookup reads as "cut here" (an answer's own last line with no
    full stop is whole)."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    mark = " " + askagent.CUT_SHORT
    cut = text[:max(1, limit - len(mark))]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip() + mark


def earlier_answer(store: AskStore) -> tuple[str, list[str], list[int]]:
    """An answer as the next question is given it: its text, the table it showed as the user sees it (its header
    with the S.No every table gets, the "|---|" line under it, then each row numbered 1, 2, 3 …, its emails' cites
    in its last cell: "| 2 | Ravi Kumar | $70/hr [#41] |", so "remove row 17" or "the 5th one" needs no counting)
    and the emails it cites. The lookup cites as [#id]: the [1] [2] of an answer it wrote are written back as the
    emails they number (a bare [1] would be read as email #1), and its table, split off its text when it was
    stored, comes with each row's emails ("the second one", "and their rates?"). What the lookup's check never read
    is said so, so the next one never takes it for what the emails say: an answer of another kind (In depth, the
    rules) or one with nothing looked up leads with askagent.UNCHECKED; a cell the user edited ends with
    askagent.EDITED, one a merge of rows changed with askagent.MERGED (a merged row's other cells cite their own
    emails, not the row's)."""
    answer = store.get("answer")
    if not isinstance(answer, dict):
        return "", [], []
    text = str(answer.get("text") or "").strip()
    if not answer.get("agent"):
        return (f"{askagent.UNCHECKED} {text}" if text else text), [], []
    if askagent.NOT_LOOKED_UP in text:
        text = f"{askagent.UNCHECKED} {text}"
    checks = answer.get("checks") if isinstance(answer.get("checks"), dict) else {}
    unproved = [str(x) for x in (checks.get("examples") or []) if str(x).strip()][:5]
    if answer.get("v") == 2 and int(checks.get("numbers_not_in_results") or 0) > 0 and unproved:
        text = f"{askagent.UNPROVED.format(', '.join(unproved))} {text}"
    tables = ((answer.get("blocks") or {}).get("tables") or {}) if isinstance(answer.get("blocks"), dict) else {}
    short = list(dict.fromkeys(str(b["unfinished"])[:300] for b in tables.values() if isinstance(b, dict) and b.get("unfinished")))[:3]
    if short:
        text = f"({' '.join(short)}) {text}"
    doubt = [str(x)[:500] for x in [*(checks.get("unsettled") or []), *(checks.get("notes") or [])] if str(x).strip()][:5]
    if doubt:
        text = f"{askagent.UNSETTLED.format(' '.join(doubt))} {text}"
    items = [i for i in (answer.get("items") or []) if isinstance(i, int) and not isinstance(i, bool)]

    def cite(m: re.Match) -> str:
        n = int(m.group(1))
        # a number no source has ("[2024]", a "[3]" of the AI's own words): as written, never left out
        return f"[#{items[n - 1]}]" if 0 < n <= len(items) else m.group(0)

    def own(cell: dict) -> list[int]:
        return [s["item_id"] for s in cell.get("src") or []
                if isinstance(s, dict) and isinstance(s.get("item_id"), int)]

    text = askagent._outside_code(text, lambda t: re.sub(r"\[(\d{1,4})\]", cite, t))     # never inside `code`
    lines: list[str] = []
    ids = list(items)
    if answer.get("table"):
        page = table.materialize(store, store.current_v(), "answer", limit=askagent.MAX_ROWS)
        cols = [c for c in page["columns"] if not c.get("hidden")]
        if cols and page["rows"]:
            lines.append("| S.No | " + " | ".join(str(c.get("label") or "") for c in cols) + " |")
            lines.append("|" + "---|" * (len(cols) + 1))
        for n, r in enumerate(page["rows"], 1):
            cells = [r["cells"].get(c["key"]) or {} for c in cols]
            # rows merged by the user: a value one row's had, or two rows' values that differ ("changed")
            merged = any(c.get("flag") == "changed" for c in cells) or \
                len({tuple(own(c)) for c in cells if c.get("v") and c.get("flag") != "edited"}) > 1
            row_ids = list(dict.fromkeys(i for c in cells for i in own(c)))[:3]
            values = []
            for c in cells:
                v = " ".join(str(c.get("v") if c.get("v") is not None else "").replace("|", "/").split())
                if v and (c.get("flag") == "edited" or any(isinstance(s, dict) and s.get("edited")
                                                           for s in c.get("src") or [])):
                    v += " " + askagent.EDITED          # the user's value, never what the row's emails say
                elif v and c.get("flag") == "changed":
                    v += " " + askagent.MERGED          # one of two rows' values: which email's is not known
                elif v and merged:
                    v += "".join(f" [#{i}]" for i in list(dict.fromkeys(own(c)))[:3])
                values.append(v)
            if values and not merged and row_ids:
                # the row's emails in its last cell, where the chat shows them
                values[-1] = (values[-1] + "".join(f" [#{i}]" for i in row_ids)).strip()
            lines.append(f"| {n} | " + " | ".join(values) + " |")
            ids += row_ids
    return text, lines, list(dict.fromkeys(ids))


def agent_hint(plan: Plan | None) -> str:
    """The search the question was first read as, for the lookup to start from (or ""). When the question's
    dates are when the emails were sent ("emails Northwind sent us in 2023"), they are in it: the plan's search
    loses its after:/before:/year: once the plan holds the dates checked against the mailbox, and a hint with no
    dates invites counting every year. Never the dates of an event ("who started in March": the email telling
    it may be sent before)."""
    if plan is None:
        return ""
    hint = str(getattr(plan, "search", "") or "")
    d1, d2 = getattr(plan, "date_from", None), getattr(plan, "date_to", None)
    if getattr(plan, "date_meaning", None) == "email" and (d1 or d2) and \
            not re.search(r"(?i)(?:^|\s)-?(?:after|before|year):", hint):
        dates = []
        try:
            if d1:
                dates.append(f"after:{date.fromisoformat(str(d1)[:10]).isoformat()}")
            if d2:
                end = date.fromisoformat(str(d2)[:10])
                dates.append(f"before:{date.fromordinal(end.toordinal() + 1).isoformat()}")
        except ValueError:
            dates = []
        hint = " ".join([hint, *dates]).strip()
    return hint if hint and search.ask_check(hint, has_index=True) else ""


def _cell_value(v: str) -> str:
    """A cell of the AI's table as stored: two values it joined with "<br>" (askagent.CELL_BREAK) on two lines."""
    v = str(v or "")
    return "\n".join(p.strip() for p in v.split(askagent.CELL_BREAK.strip()) if p.strip()) \
        if askagent.CELL_BREAK.strip() in v else v


# is:sent / is:received standing alone in a list's query: the side it is of ("emails we sent …"), said as a
# list of emails says it, never "(searched: is:sent)"
_OUR_SIDE = re.compile(r"(?i)(?<!\S)is:(sent|received)(?!\S)")


def list_headline(n: int, query: str, *, cut: bool = False) -> str:
    """The line that leads a list of emails the AI asked for with show_emails and wrote no words for: what the
    list is, said from its query as a list of emails says it (mails.headline: "133 emails since 2024-03-01 that
    we have not replied to, with attachments."), never a bare "133 emails." that drops what was asked. The bare
    count when no query is known or it cannot be said."""
    bare = f"{_count(n, 'email')}."
    try:
        q = askagent._plain_query(query or "")
        if not q.strip():
            return bare
        direction = "any"
        sides = [m for m in _OUR_SIDE.finditer(q)]
        alone = [m for m in sides if q.count('"', 0, m.start()) % 2 == 0 and
                 not re.search(r"(?:^|\s)OR\s*$", q[:m.start()]) and not re.match(r"\s*OR(?:\s|$)", q[m.end():])]
        if alone and len({m.group(1).lower() for m in alone}) == 1 and len(alone) == len(sides):
            direction = alone[0].group(1).lower()
            q = " ".join(_OUR_SIDE.sub(" ", q).split())
        plan = askplan.mails_plan(None, direction=direction)
        plan.search = q
        info = {"count": int(n), **({"cut": True} if cut else {})}
        # "emails we sent sent to kavya@…": the side and its to: said once
        return mails.headline(info, plan).replace(" we sent sent to ", " we sent to ") or bare
    except Exception:           # never an answer lost for the line that leads it
        log.debug("list headline: query not said", exc_info=True)
        return bare


def _agent_table(final: askagent.Final, requested: list[str] | None = None, *,
                 blank_missing: bool = True) -> tuple[list[dict], list[Row]]:
    """The AI's own table as a stored list: one column per label (keys c1, c2 …), each cell with the emails its
    row came from. A date or a number is kept sortable (norm); a column of dates or amounts says so (kind: a sort
    is then by date or by amount, "oldest first"). A cell the AI left blank is a blank value ("" as it wrote it:
    every file shows it blank, as the chat does); blank_missing (the old check path): flagged "missing" (a value
    the check left out, which the files say is "Not stated")."""
    # Only remap unambiguous matches. Never guess that two different labels mean the same
    # thing, or lose a verified column when the model used different terminology.
    if requested and len(requested) <= askagent.MAX_COLUMNS:
        order = {name.casefold(): i for i, name in enumerate(final.columns)}
        wanted = [label.casefold() for label in requested]
        if len(order) == len(final.columns) and order and order.keys() <= set(wanted):
            final.rows = [([cells[order[k]] if k in order and order[k] < len(cells) else ""
                            for k in wanted], ids) for cells, ids in final.rows]
            final.columns = requested
    final.rows = [([_cell_value(c) for c in cells], ids) for cells, ids in final.rows]
    cols = [{"key": f"c{i + 1}", "label": label, "field": f"c{i + 1}", "hidden": False,
             **({} if blank_missing else {"as_written": True})} for i, label in enumerate(final.columns)]
    for i, col in enumerate(cols):
        kind = table.column_kind([cells[i] for cells, _ in final.rows if i < len(cells)])
        if kind:
            col["kind"] = kind
    rows = []
    for n, (cells, ids) in enumerate(final.rows):
        src = [{"item_id": i} for i in ids]
        info = {"kind": "agent", "cells": {}}
        for col, v in zip(cols, cells):
            if v:
                info["cells"][col["key"]] = {"v": v, "norm": _sortable(v), "src": src, "also": [], "flag": "ok"}
            elif blank_missing:
                info["cells"][col["key"]] = {"v": "", "norm": None, "src": [], "also": [], "flag": "missing"}
            else:
                info["cells"][col["key"]] = {"v": "", "norm": None, "src": [], "also": [], "flag": "ok"}
        key = "agent:" + hashlib.sha1(f"{n}|{'|'.join(cells)}".encode("utf-8")).hexdigest()[:16]
        rows.append(Row(row_id=0, row_key=key, anchored=True, info=info))
    return cols, rows


def _sortable(v: str):
    t = v.strip()
    m = re.fullmatch(r"[$₹£€]?\s?(\d[\d,]*(?:\.\d+)?)\s*(/\s?hr|/hour|per hour|k)?", t, re.I)
    if m:
        try:
            return float(m.group(1).replace(",", "")) * (1000 if (m.group(2) or "").lower() == "k" else 1)
        except ValueError:
            return t.casefold()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        return t
    return t.casefold()


def _build_mails(store: AskStore, ask_dir: Path, conn, set_state: Callable[..., None] | None = None,
                 today: date | None = None) -> None:
    """A list of emails (route "mails"), counted and listed from the mailbox with no AI."""
    request = str(store.get("request", "") or "")
    plan = store.plan()
    if plan is None or plan.route != "mails":
        plan = mails.plan_for(request, conn, today or date.today()) or askplan.mails_plan(None)
    within = store.get("within_items")
    if _REPLY_FILTER.search(str(getattr(plan, "search", "") or "")) and not _holds_sent(conn):
        # "emails I have not replied to": an inbox alone cannot tell (every email would be listed as unanswered)
        _no_sent_list(store, ask_dir, plan, set_state)
        return
    info = mails.mail_rows(conn, plan, tz_min=textutil.tz_minutes(store.get("tz_min")),
                           within=within if isinstance(within, list) else None)
    if len(info.get("namesakes") or []) > 1 or info.get("several"):
        # everyone by that name, or every address of one person, as listed: kept by name, as "Name <address>"
        # (and a question built from it) is that address only
        plan.person = info["who"].get("name") or plan.person
    elif info.get("who"):
        plan.person = mails.who_text(info, plan)
    # nobody found: plan.person stays as typed, never shown as someone found ("With: Priya Sharma <...>")
    store.save_plan(plan)
    rows = info["rows"]
    for r, rid in zip(rows, store.row_ids_for([[r.row_key] for r in rows]), strict=True):
        r.row_id = rid
    rev = store.replace_rows(rows, [])
    store.add_items_meta(info["metas"])
    store.put("columns", plan.columns)
    store.put("also_found", info.get("also_found") or [])
    # the chips say what was listed: no "With" for someone not found (the words searched instead), and no start
    # date the question did not ask
    d1, d2 = mails.shown_dates(plan, info.get("first_day") or "")
    view = dataclasses.replace(plan, date_from=d1, date_to=d2, extra_terms=list(plan.extra_terms or []))
    if info.get("not_found"):
        view.person = None
        view.extra_terms += [info["as_word"]] if info.get("as_word") else []
    chips = askplan.chips(view, stages=[], piles=[], also_found=info.get("also_found"))
    store.put("understood", chips)
    store.put("searched", {"mails": True})
    store.put("mailbox_dates", mails.mailbox_dates(conn))   # what "in March" means in a message typed after it
    text = mails.headline(info, plan)
    source = getattr(plan, "source", None)
    if source in _THOSE_WORDS:
        # "show me those emails" after an answer (app._those_emails): the emails it cites, counts or lists, not a
        # list changed in the chat (r4-product-10)
        text = f"{_count(info['count'], 'email')}: the ones the answer it was asked after {_THOSE_WORDS[source]}."
    store.put("answer", {"text": text, "parts": [], "count": info["count"]})
    store.put("empty_label", None if rows else text)
    n = len(rows)
    label = f"Listed {_count(info['count'], 'email')}." if info["count"] else "No emails matched."
    store.put("list_label", label)
    fields = {"matched": info["count"], "set_aside": 0, "convs": 0, "cap": 0, "cap_hit": False, "done": 0,
              "total": 0, "rows": n, "review": 0, "outside": 0, "unread": 0, "eta_s": 0, "why": None,
              "resume_at": None, "note": None, "error": None}
    store.event("understood")
    store.event("rows", rows_rev=rev, rows=n, review=0, outside=0)
    if set_state is not None:
        set_state("done", label, **fields)
    else:
        AskStore.write_state(ask_dir, state="done", label=label, **fields)
        store.event("state", state="done", label=label)
    store.event("done", label=label)


CITED_SOURCE = "cited"           # a list of the emails an answer cites ("show me those emails"): plan.source
COUNTED_SOURCE = "counted"       # … the emails an answer in words counted ("We received 52 emails in 2024.")
LISTED_SOURCE = "listed"         # … the emails an answer lists
_THOSE_WORDS = {CITED_SOURCE: "cites", COUNTED_SOURCE: "counted", LISTED_SOURCE: "lists"}
_REPLY_FILTER = re.compile(r"(?i)(?:^|[\s(])is:(?:unanswered|awaiting)\b")
NO_SENT_MAIL = ("This mailbox holds no email sent by us (it has no Sent folder), so it cannot tell which emails were "
                "answered and which were not. Open a mailbox file that includes the Sent folder to ask this.")


def _holds_sent(conn) -> bool:
    """The mailbox holds emails our side sent (a Sent folder, or the owner's own): is:unanswered can be told."""
    try:
        return conn.execute(f"SELECT 1 FROM items i WHERE {mails._BASE} AND {mails._sent_sql(conn)} LIMIT 1"
                            ).fetchone() is not None
    except sqlite3.Error:
        return True


def _no_sent_list(store: AskStore, ask_dir: Path, plan: Plan, set_state: Callable[..., None] | None) -> None:
    """A list of emails not replied to (or awaiting a reply) from a mailbox with no sent email: none is listed,
    and the answer says why, never every received email as "not replied to"."""
    store.save_plan(plan)
    rev = store.replace_rows([], [])
    store.put("columns", plan.columns)
    store.put("searched", {"mails": True})
    store.put("answer", {"text": NO_SENT_MAIL, "parts": [], "count": 0})
    store.put("empty_label", NO_SENT_MAIL)
    label = "Not listed: this mailbox holds no email sent by us."
    store.put("list_label", label)
    fields = {"matched": 0, "set_aside": 0, "convs": 0, "cap": 0, "cap_hit": False, "done": 0, "total": 0,
              "rows": 0, "review": 0, "outside": 0, "unread": 0, "eta_s": 0, "why": None, "resume_at": None,
              "note": None, "error": None}
    store.event("rows", rows_rev=rev, rows=0, review=0, outside=0)
    if set_state is not None:
        set_state("done", label, **fields)
    else:
        AskStore.write_state(ask_dir, state="done", label=label, **fields)
        store.event("state", state="done", label=label)
    store.event("done", label=label)


def _files_plan_for(request: str, conn, today: date) -> Plan:
    """The files plan of a question, its dates and names read against this mailbox."""
    known = lambda name: mails.is_known(conn, name)      # noqa: E731
    found = askplan.files_request(request, known, today=today, stats=mails.mailbox_dates(conn)) or {}
    return askplan.files_plan_for(request, found, today=today, stats=mails.mailbox_dates(conn))


def _build_files(store: AskStore, ask_dir: Path, conn, set_state: Callable[..., None] | None = None,
                 today: date | None = None) -> None:
    """A list of attachments (route "files"), found and listed from the mailbox with no AI."""
    request = str(store.get("request", "") or "")
    plan = store.plan()
    if plan is None or plan.route != "files":
        plan = _files_plan_for(request, conn, today or date.today())
    info = files.file_rows(conn, plan, tz_min=textutil.tz_minutes(store.get("tz_min")))
    if info.get("who"):
        plan.person = mails.who_text(info, plan)
    store.save_plan(plan)
    rows = info["rows"]
    for r, rid in zip(rows, store.row_ids_for([[r.row_key] for r in rows]), strict=True):
        r.row_id = rid
    rev = store.replace_rows(rows, [])
    store.add_items_meta(info["metas"])
    columns = plan.columns
    if any((r.info["cells"].get("found") or {}).get("v") not in (None, "", "Not stated") for r in rows):
        columns = [dict(c, hidden=False) if c["key"] == "found" else c for c in columns]
    store.put("columns", columns)
    store.put("also_found", info.get("also_found") or [])
    d1, d2 = mails.shown_dates(plan, info.get("first_day") or "")
    view = dataclasses.replace(plan, date_from=d1, date_to=d2, extra_terms=list(plan.extra_terms or []))
    if info.get("not_found"):
        view.person = None
        view.extra_terms += [info["as_word"]] if info.get("as_word") else []
    store.put("understood", askplan.chips(view, stages=[], piles=[], also_found=info.get("also_found")))
    store.put("searched", {"files": True})
    store.put("mailbox_dates", mails.mailbox_dates(conn))
    text = files.headline(info, plan)
    store.put("answer", {"text": text, "parts": [], "count": info["count"]})
    store.put("empty_label", None if rows else text)
    n = len(rows)
    label = f"Listed {_count(info['count'], 'attachment')}." if info["count"] else "No attachments matched."
    store.put("list_label", label)
    fields = {"matched": info["count"], "set_aside": 0, "convs": 0, "cap": 0, "cap_hit": False, "done": 0,
              "total": 0, "rows": n, "review": 0, "outside": 0, "unread": 0, "eta_s": 0, "why": None,
              "resume_at": None, "note": None, "error": None}
    store.event("understood")
    store.event("rows", rows_rev=rev, rows=n, review=0, outside=0)
    if set_state is not None:
        set_state("done", label, **fields)
    else:
        AskStore.write_state(ask_dir, state="done", label=label, **fields)
        store.event("state", state="done", label=label)
    store.event("done", label=label)


# --------------------------------------------------------------------------------------------- a list's life
# A list made without the AI (people, emails) is finished once built. The AI may then change it (the question's
# own "everyone except acmetalent", or a message typed after it); whatever happens to those changes, the list
# itself ends done, with its own label and counts.

def built_list(store: AskStore) -> bool:
    """A list of people or emails, already built."""
    plan = store.plan()
    return plan is not None and plan.route in ("directory", "mails", "files") and store.get("searched") is not None


def _first(task: Task) -> bool:
    """The question's own narrowing of its list (no chat message: the question is the change)."""
    return isinstance(task.payload, dict) and bool(task.payload.get("first"))


def _not_narrowed(store: AskStore, why: str) -> None:
    """The question's narrowing was not made: kept with the question, so its reply and files say so after any
    later change. The list as it is now is what the question found."""
    store.put("not_narrowed", {"why": str(why or "").strip()})
    store.put("found_v", store.current_v())
    store.put("narrowing", False)


def not_narrowed_note(info) -> str | None:
    """The chat's line for a question whose list could not be narrowed, or only in part (`info`: its stored
    "not_narrowed")."""
    if not isinstance(info, dict):
        return None
    if info.get("part"):
        return NOTE_NARROWED_IN_PART
    return f"{NOTE_NOT_NARROWED} {info.get('why') or ''}".strip()


def not_narrowed_file(info) -> str | None:
    """The same, as a file of the list says it."""
    if not isinstance(info, dict):
        return None
    if info.get("part"):
        return NOTE_NARROWED_IN_PART
    return f"{FILE_NOT_NARROWED} {info.get('why') or ''}".strip()


def _close_changes(store: AskStore, why: str, again: str = "") -> None:
    """Changes to a list the AI will not make now: their chat messages say why ("That change was not made. The
    AI service is busy. Type it again in a few minutes."), and the question's own narrowing is marked not made."""
    open_ = [t for status in ("pending", "running") for t in store.tasks(status=status, kinds=("refine",))]
    if any(_first(t) for t in open_):
        _not_narrowed(store, why)
    store.end_refines(" ".join(x for x in ("That change was not made.", why, again) if x))


def _list_label(store: AskStore) -> str:
    """The list's own label: as built ("Everyone in this mailbox: 103 people and companies."), or as the
    question's narrowing left it."""
    plan = store.plan()
    if plan is not None and plan.route in ("mails", "files"):
        return mails_list_label(store)
    label = str(store.get("list_label") or "")
    if label:
        return label
    return f"Everyone in this mailbox: {_n(len(store.rows()))} people and companies."


def mails_list_label(store: AskStore, v: int | None = None, counts: dict | None = None) -> str:
    """A list of emails' label as its table is now: "Listed 24 emails." as built, "Showing 3 of the 24 emails
    listed." or "None of the 24 emails listed are left." after a change (a filter, a deleted row)."""
    n = int((store.get("answer") or {}).get("count") or 0)
    plan = store.plan()
    noun = "attachment" if plan is not None and plan.route == "files" else "email"
    built = str(store.get("list_label") or "") or (f"Listed {_count(n, noun)}." if n else f"No {noun}s matched.")
    if not n:
        return built
    try:
        v = store.current_v() if v is None else v
        now = int((counts if counts is not None else table.counts(store, v)).get("answer") or 0)
        first = int(table.counts(store, 1).get("answer") or 0)
    except Exception as e:          # the label as built: only the words lag behind
        log.info("mail list counts unavailable: %s", type(e).__name__)
        return built
    if now == first:
        return built
    if not now:
        return f"None of the {_count(n, noun)} listed are left."
    return f"Showing {_n(now)} of the {_count(n, noun)} listed."


def _list_done(store: AskStore) -> tuple[str, dict]:
    """(label, state fields) of a list shown done as it is now."""
    if store.get("narrowing"):       # its narrowing ended without a word (given up after tries): said so
        _not_narrowed(store, "")
    if store.get("stopped"):
        store.put("stopped", False)
    counts = table.counts(store, store.current_v())
    return _list_label(store), {"why": None, "resume_at": None, "cause": None, "error": None, "narrowing": None,
                                "note": not_narrowed_note(store.get("not_narrowed")),
                                "rows": int(counts.get("answer") or 0), "review": int(counts.get("review") or 0),
                                "outside": int(counts.get("outside") or 0)}


def settle_list(ask_dir: Path, why: str) -> bool:
    """For the Manager, on an ask no child holds: a list whose changes (or narrowing) will not be made now (Stop,
    the session ending, Ask switched off) has them closed with `why` and is shown done as it is. False when the
    ask is not a built list (the caller stops or fails it as any other)."""
    ask_dir = Path(ask_dir)
    try:
        store = AskStore(ask_dir)
    except (OSError, sqlite3.Error):
        return False
    try:
        if not built_list(store):
            return False
        _close_changes(store, why)
        label, fields = _list_done(store)
        was = AskStore.read_state(ask_dir).get("state")
        AskStore.write_state(ask_dir, state="done", label=label, **fields)
        if was != "done":
            store.event("state", state="done", label=label)
            store.event("done", label=label)
        log.info("ask %s list kept as it is", _tag(ask_dir))
        return True
    except Exception as e:          # the caller then stops or fails it as any other ask
        log.info("ask %s list not settled: %s", _tag(ask_dir), type(e).__name__)
        return False
    finally:
        store.close()


def run_static(ask_dir: Path, session_dir: Path) -> None:
    """Builds an ask that needs no AI ("Everyone in this mailbox", a list of emails). Synchronous; the caller
    holds the ask."""
    ask_dir, session_dir = Path(ask_dir), Path(session_dir)
    tag = _tag(ask_dir)
    store = conn = None
    try:
        store = AskStore(ask_dir)
        conn = indexdb.open_mail(session_dir)
        if not indexdb.has_index(conn):
            label = LABEL_NO_INDEX
            AskStore.write_state(ask_dir, state="failed", label=label, error="index")
            store.event("error", code="index", label=label)
            return
        if store.get("kind") == "mails":
            _build_mails(store, ask_dir, conn)
        elif store.get("kind") == "files":
            _build_files(store, ask_dir, conn)
        else:
            _build_directory(store, ask_dir, conn)
        log.info("ask %s built without AI", tag)
    except Exception as e:
        log.error("ask %s build without AI failed: %s", tag, type(e).__name__)
        if ask_dir.is_dir():
            AskStore.write_state(ask_dir, state="failed", label=LABEL_INTERNAL, error="internal")
        if store is not None:
            try:
                store.event("error", code="internal", label=LABEL_INTERNAL)
            except Exception:
                pass
    finally:
        if conn is not None:
            conn.close()
        if store is not None:
            store.close()


run_directory = run_static      # the name the directory had before mail lists joined it


NEWEST = "answer_newest"     # meta key: no email held the question's words; the newest conversations stood in


def read_note(read: int, total: int, newest: bool = False) -> str:
    """"Read the 9 most relevant of 143 matching conversations." (or all of them). newest: no email held the
    words of the question and the newest conversations were read instead: never called matching then."""
    read, total = int(read or 0), max(int(total or 0), int(read or 0))
    if newest:
        return (f"No email held the words of your question, so the {_n(read)} newest "
                f"{'conversation was' if read == 1 else 'conversations were'} read instead.")
    if read >= total:
        return f"Read {read_all(total)}."
    return f"Read the {_n(read)} most relevant of {_count(total, 'matching conversation')}."


def _merged_points(before: list, new: list) -> list:
    """An In depth answer's points after another round: the earlier ones, then each new one, once. A point the AI
    wrote again in the merged answer (the same words) is the earlier one, with the emails of both, never a second
    bullet."""
    out: list[dict] = []
    seen: dict[str, dict] = {}
    for p in [*before, *new]:
        if not isinstance(p, dict) or not str(p.get("text") or "").strip():
            continue
        key = " ".join(str(p["text"]).split()).casefold()
        src = [x for x in p.get("src") or [] if isinstance(x, dict)]
        if key in seen:
            have = {x.get("item_id") for x in seen[key]["src"]}
            seen[key]["src"] = seen[key]["src"] + [x for x in src if x.get("item_id") not in have]
            continue
        seen[key] = {**p, "src": list(src)}
        out.append(seen[key])
    return out


def answer_reading(store: AskStore) -> dict:
    """A written answer's reading, counted (no words): {"total": matching conversations, "read": conversations
    read, "deep", "tried": conversations cut into parts, "parts", "parts_read", "given_up": parts the AI service
    gave no answer for MAX_PART_TRIES times}. Moderate counts a conversation read when a part of it was (its
    later parts are left out on purpose and said so: left_out); In depth only when every part of it was."""
    us = store.units()
    deep = store.get("depth") == "deep"
    done = [u for u in us if u.status == "read"]
    if deep:
        tried = {r.conv for r in store.ranked()} | {u.conv for u in us}
        read = len(tried - {u.conv for u in us if u.status != "read"})
    else:
        tried = {u.conv for u in done}
        read = len(tried)
    tries = store.get(DEEP_TRIES) or {}
    given_up = sum(1 for u in us if u.status == "failed" and int(tries.get(u.unit_id) or 0) >= MAX_PART_TRIES) \
        if deep and isinstance(tries, dict) else 0
    total = max(int(store.get("answer_total") or 0), read, len(tried) if deep else 0)
    return {"total": total, "read": read, "deep": deep, "tried": len(tried), "parts": len(us),
            "parts_read": len(done), "given_up": given_up}


def answer_read_note(store: AskStore) -> str | None:
    """What a written answer read, for its chat block, its state label and its files (None for other asks).
    Moderate: read_note. In depth, with anything left: "Read 250 of 268 parts of 142 conversations." (and the
    conversations not cut yet, and the parts the AI service gave no answer for), never a complete note."""
    if store.get("answer_total") is None:
        return None
    info = answer_reading(store)
    newest = bool(store.get(NEWEST))
    if not info["deep"] or newest or info["read"] >= info["total"]:
        return read_note(info["read"], info["total"], newest)
    untried = max(0, info["total"] - info["tried"])
    if info["parts"]:
        note = (f"Read {_n(info['parts_read'])} of {_count(info['parts'], 'part')} of "
                f"{_count(info['tried'], 'conversation')}")
        if untried:
            note += f"; {_count(untried, 'more conversation')} {'was' if untried == 1 else 'were'} not read yet"
    else:
        note = f"Read 0 of {_count(info['total'], 'conversation')}"
    note += "."
    if info["given_up"]:
        n = info["given_up"]
        note += (f" {_count(n, 'part')} could not be read: the AI service gave no answer for "
                 f"{'it' if n == 1 else 'them'}.")
    return note


def answer_left_out_note(store: AskStore) -> str | None:
    """left_out_note for the chat and the state label: an In depth answer's parts not read are told by its read
    note (answer_read_note), so they are not told twice."""
    try:
        counts = left_out(store)
        if store.get("depth") == "deep":
            counts = {k: v for k, v in counts.items() if k not in ("parts", "parts_convs")}
        return left_out_note(counts)
    except Exception as e:          # a note only
        log.info("left-out counts skipped: %s", type(e).__name__)
        return None


def _rounds(sizes: list[int], budget: int) -> int:
    """How many In depth rounds these parts take, packed in order as deep_batch packs them."""
    rounds, used = 0, 0
    for s in sizes:
        if used and used + s > budget:
            rounds, used = rounds + 1, 0
        used += s
    return rounds + (1 if used else 0)


# "read more", "read the rest", "keep reading", "read the next ones", "more conversations please"
_MORE = re.compile(r"(?i)^\s*(?:(?:please|ok(?:ay)?|now|and|then)[\s,]+)*(?:read|go\s+through|look\s+at|check)\s+"
                   r"(?:the\s+)?(?:more|rest|others|remaining|next(?:\s+(?:ones|batch|\d+))?|all(?:\s+of\s+them)?)"
                   r"(?:\s+(?:ones|conversations?|emails?|of\s+them|too|as\s+well))?(?:\s+please)?\s*[.!?]*\s*$|"
                   r"^\s*(?:keep|continue)\s+reading(?:\s+please)?\s*[.!?]*\s*$|"
                   r"^\s*(?:read\s+)?more\s+(?:conversations|emails)(?:\s+please)?\s*[.!?]*\s*$")


def wants_more(text: str) -> bool:
    """A message asking a written answer to read the next conversations ("read more", "read the rest")."""
    return bool(_MORE.match(text or ""))


def _part_items(answer: dict) -> list[int]:
    """The emails an answer stored before it kept its "items" cites (its points' sources)."""
    out: list[int] = []
    for p in answer.get("parts") or []:
        for s in (p.get("src") if isinstance(p, dict) else None) or []:
            if isinstance(s, dict) and isinstance(s.get("item_id"), int):
                out.append(s["item_id"])
    return out


def _stand_ins(ranked: list) -> bool:
    """These conversations are funnel.top_conversations' stand-ins (no email held the words): the newest."""
    return bool(ranked) and all(r.match == "newest" for r in ranked)


LEFT_OUT = "left_out"     # meta key: {unit_id: {"emails", "tracker_rows": counts, "atts", "part": file blobs}}


def _with_left_out(store: AskStore, label: str) -> str:
    """A state label, with what the conversations read left out (counts only: state.json holds no words)."""
    note = answer_left_out_note(store)      # the label tells an In depth answer's parts not read itself
    return f"{label.rstrip()} {note}" if note else label


def keep_left_out(store: AskStore, left: dict, unit_ids: list[str]) -> None:
    """Keeps what units.build_units left out of these units (stored units only): counts and file blobs, no
    words of any email."""
    mine = {u: left[u] for u in unit_ids if left.get(u)}
    if mine:
        store.put(LEFT_OUT, {**(store.get(LEFT_OUT) or {}), **mine})


def left_out(store: AskStore) -> dict:
    """What the conversations read left out, added up: {"emails": emails of long conversations not read,
    "tracker_rows": matching tracker rows not sent, "atts": attachments that could not be read, "part":
    attachments read only in part}; an In depth answer also {"parts", "parts_convs"}: its parts not read (yet),
    and in how many conversations. Counts only."""
    by_unit = store.get(LEFT_OUT) or {}
    out = {"emails": 0, "tracker_rows": 0, "atts": 0, "part": 0}
    if store.get("depth") == "deep" and store.get("answer_total") is not None and not store.get("agent"):
        unread = [u for u in store.units() if u.status != "read"]
        if unread:
            out.update(parts=len(unread), parts_convs=len({u.conv for u in unread}))
    if not isinstance(by_unit, dict) or not by_unit:
        return out
    read = {u.unit_id for u in store.units("read")}
    atts: set[str] = set()
    part: set[str] = set()
    for uid, x in by_unit.items():
        if uid not in read or not isinstance(x, dict):
            continue
        out["emails"] += int(x.get("emails") or 0)
        out["tracker_rows"] += int(x.get("tracker_rows") or 0)
        if x.get("parts_cut"):          # Moderate: a long conversation's later parts, cut on purpose
            out["parts"] = int(out.get("parts") or 0) + int(x["parts_cut"])
            out["parts_convs"] = int(out.get("parts_convs") or 0) + 1
        atts.update(x.get("atts") or [])
        part.update(x.get("part") or [])
    out["atts"], out["part"] = len(atts), len(part - atts)
    return out


def left_out_note(counts: dict | None) -> str | None:
    """"12 emails in long conversations were not read. 3 attachments could not be read (too large, scanned or
    locked). 1 attachment was read only in part (its first pages)." None when nothing was left out."""
    c = counts or {}

    def were(n) -> str:
        return "was" if int(n) == 1 else "were"

    out = []
    if c.get("emails"):
        out.append(f"{_count(c['emails'], 'email')} in long conversations {were(c['emails'])} not read.")
    if c.get("tracker_rows"):
        out.append(f"{_count(c['tracker_rows'], 'matching row')} of long tracker files {were(c['tracker_rows'])} "
                   "not read.")
    if c.get("atts"):
        out.append(f"{_count(c['atts'], 'attachment')} could not be read (too large, scanned or locked).")
    if c.get("part"):
        out.append(f"{_count(c['part'], 'attachment')} {were(c['part'])} read only in part (the first pages).")
    if c.get("parts"):
        out.append(f"{_count(c['parts'], 'part')} of {_count(c.get('parts_convs') or 1, 'conversation')} "
                   f"{were(c['parts'])} not read.")
    return " ".join(out) or None


def _first_units(us: list[Unit], budget: int) -> list[Unit]:
    out, used = [], 0
    for u in us:
        if out and used + u.est_tokens > budget:
            break
        out.append(u)
        used += u.est_tokens
    return out


# --------------------------------------------------------------------------------------------- entry point

def run(ask_dir: Path, session_dir: Path, *, provider, ledger_path: Path, deadline: float,
        limits: JobLimits | None = None, debug: bool = False, today: date | None = None,
        clock: Callable[[], float] = time.time) -> int:
    """One round of an ask, in the ask child. Returns EXIT_DONE, EXIT_PAUSED, EXIT_DEADLINE or EXIT_YIELD.
    `clock` may carry a `sleep(seconds)` method (a test clock); waits then use it instead of time.sleep."""
    ask_dir = Path(ask_dir)
    try:
        job = _Job(ask_dir, Path(session_dir), provider=provider, ledger_path=Path(ledger_path), deadline=deadline,
                   limits=limits or JobLimits.from_config(), debug=debug, today=today or date.today(), clock=clock)
    except Exception as e:
        log.error("ask %s could not start: %s", _tag(ask_dir), type(e).__name__, exc_info=debug)
        if ask_dir.is_dir():         # a deleted ask has nowhere to say so, and nobody to tell
            AskStore.write_state(ask_dir, state="failed", label=LABEL_INTERNAL, error="internal")
        return EXIT_DONE
    terms = config.ASK_TERMS
    try:
        # this process answers this one question: the user's own rules are read wherever the office's terms are
        config.ASK_TERMS = askrules.with_rules(terms, askrules.clean(job.store.get(askrules.KEY)))
        return job.run()
    finally:
        config.ASK_TERMS = terms
        job.close()
