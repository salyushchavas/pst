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
import time
from datetime import date
from pathlib import Path
from typing import Callable

from . import (askchat, askplan, askread, config, files, funnel, indexdb, llm, mails, people, prompts, refine, skills,
               table, textutil, units, verify)
from .aitypes import (AuthFailed, BadOutput, ChatRequest, ChatResult, OutputTruncated, ProviderUnavailable,
                      QuotaExhausted, Refused, RequestTooLarge, Stopped, TlsFailed)
from .askstore import AskStore, JobLimits, Plan, Task, Unit
from .mask import Masker
from .ratelimit import MINUTE_SHARE, Ledger, Limiter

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
NOW_INTERNAL = "Something went wrong."
AGAIN_LATER = "Type it again later."
AGAIN_SOON = "Type it again in a few minutes."
LABEL_UNSUPPORTED = "Not answered: Ask answers only from the emails in this mailbox."
LABEL_ANSWERING = "Reading the conversations that match best…"
ANSWER_CONVS = 12             # conversations a written answer may read (as many as fit in one request)
ANSWER_PAID_REQUEST = 16_000  # one answer request's tokens on a paid plan (the free plan's request size otherwise)
NO_ANSWER = "The AI service could not answer from these emails. Ask again, or say it another way."
WHY_STOPPED = "Stopped by you."
WHY_DEADLINE = "This mailbox session is ending."
WHY_QUOTA = "The free AI allowance will not return before this file is deleted."
WHY_LIMIT = "The AI service's daily limit will not allow more before this file is deleted."
WHY_CAP = "This site's daily limit on AI use will not allow more before this file is deleted."
WAIT_MINUTE = "Waiting {s} s for the per-minute limit"
WAIT_BUSY = "The AI service is busy; trying again in {s} s"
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
PAID_TOKENS_PER_MINUTE = 130_000   # measured on Groq's Dev tier, one call at a time
TYPICAL_UNIT = 900
TYPICAL_EMAILS = 4
# Seconds one reading call takes, for the time estimate until this ask has its own (measured live on
# gpt-oss-120b, 2026-12-11: median 2.7 s, 90% within 4 s). Calls go one after another, so on a paid plan, where
# the per-minute tokens no longer set the pace, this does.
CALL_SECONDS = 4.0
REFUSED_NOTE = "the AI service refused this request"
SAFETY_MARGIN_S = 60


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
    what = "every conversation" if est.get("deep") else "what the search found"
    cost = est.get("cost") or 0
    money = "under $0.01" if cost < 0.01 else f"${cost:,.2f}"
    return (f"Ready to read {what}: {_count(est.get('convs'), 'conversation')} ({_count(est.get('emails'), 'email')}, "
            f"{_count(est.get('atts'), 'attachment')}), about {_tokens(int(est.get('tokens') or 0))} tokens, about "
            f"{money} and {_duration(60 * int(est.get('minutes') or 1))}. Press Start reading.")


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
        self.current: Task | None = None
        self.answered = False         # the service answered the current task this round (a cut-off answer too)
        self.last_state: str | None = None
        self.noted = False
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
        try:
            result = llm.call(self.provider, self.limiter, req, should_stop=self.should_stop, on_wait=self.on_wait)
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
        return result

    def on_wait(self, seconds: float, why: str) -> None:
        s = max(1, round(seconds))
        note = (WAIT_MINUTE if why == "minute_limit" else WAIT_BUSY).format(s=s)
        AskStore.write_state(self.dir, note=note)
        self.noted = True
        self.store.event("wait", seconds=s, why=why)

    # ------------------------------------------------------------------ the round
    def run(self) -> int:
        try:
            self.start_round()
            self.plan_step()
            if self.plan.route == "answer":
                return self.answer_step()
            self.timeline_step()
            self.search_step()
            self.confirm_step(self.store.ranked("queued"))
            return self.task_loop()
        except _Exit as e:
            return e.code
        except _Fail as e:
            self.requeue()
            return self.fail(e.code, e.label)
        except QuotaExhausted as e:
            return self.pause("quota", e.resume_at, source=getattr(e, "source", None))
        except ProviderUnavailable as e:
            return self.pause("busy", e.retry_at)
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
        model = getattr(self.provider, "model", "") or "default"
        self.ledger = Ledger(self.ledger_path, model)
        self.limiter = Limiter(self.ledger, tpm=self.limits.tpm, rpd=self.limits.rpd, tpd=self.limits.tpd,
                               clock=self.clock, sleep=getattr(self.clock, "sleep", time.sleep),
                               probe_per_task=True, owner_set=getattr(self.limits, "owner_set", ()))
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
            else:
                plan = askplan.quick_route(request, today=self.today, stats=mails.mailbox_dates(self.conn))
                if plan is None:
                    try:
                        plan = askplan.make_plan(request, askplan.mailbox_stats(self.conn), self.call, self.today)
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
            return self.list_change_failed(NOW_BUSY, AGAIN_SOON)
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
        if self.store.get("answer") is None:
            sent = [u for u in self.store.units() if u.status == "unread"] or self.store.units()
            if not sent:
                words = ", ".join(funnel.answer_words(plan)[:4]) or "the words of your question"
                where = "in this mailbox"
                if plan.date_from or plan.date_to:
                    where = (f"from {plan.date_from} to {plan.date_to}" if plan.date_from and plan.date_to else
                             f"since {plan.date_from}" if plan.date_from else f"up to {plan.date_to}")
                self.store.put("answer", {"text": f"I found no emails about {words} {where}.", "parts": [],
                                          "convs": 0, "emails": 0})
            else:
                self.set_state("reading", LABEL_ANSWERING, **self.progress())
                self.answer_call(sent)
        while self.deep():      # In depth: the next conversations, round after round, until all are read
            total, read = self.answer_counts()
            answer = self.store.get("answer") or {}
            if read >= total or answer.get("failed") or answer.get("failed_more"):
                break
            _, sent = self.answer_next(dict(answer))
            if not sent:
                break
            self.checkpoint()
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

    # ------------------------------------------------------------------ check before reading
    def confirm_step(self, convs: list, *, answer: bool = False, tried: set | None = None) -> None:
        """Before the first read: what it will send and cost. In depth always waits for Start (Continue), and
        so does a Moderate read costing over AI_CONFIRM_COST; a cheaper one starts at once. Start sets
        "confirmed" (sessions.continue_ask), so later rounds read on."""
        if self.store.get("confirmed") or not convs:
            return
        est = self.estimate(convs, answer=answer, tried=tried or set())
        if not self.deep() and est["cost"] <= config.AI_CONFIRM_COST:
            self.store.put("confirmed", True)
            return
        self.store.put("estimate", est)
        self.store.put("stopped", True)
        label = confirm_label(est)
        self.set_state("partial", label, why="confirm", note=None, resume_at=None, **self.progress())
        self.store.event("partial", label=label)
        log.info("ask %s waits for Start: %d conversations, about %d tokens", self.tag, est["convs"], est["tokens"])
        raise _Exit(EXIT_DONE)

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
            calls = math.ceil(data / max(1, self.answer_budget()))
            _, room = self.answer_room()
            prompt = data + calls * (CALL_OVERHEAD + room // 2)
            output = calls * (CALL_REASONING + room // 2)
        else:
            calls = math.ceil(data / max(1, self.limits.data_tokens))
            prompt = data + calls * CALL_OVERHEAD
            output = calls * (CALL_REASONING + CALL_ANSWER)
        cost = prompt / 1e6 * config.AI_PRICE_INPUT + output / 1e6 * config.AI_PRICE_OUTPUT
        rate = PAID_TOKENS_PER_MINUTE if self._paid() else max(1000, self.limits.tpm)
        arg = json.dumps([r.conv for r in convs])
        emails, atts = self.conn.execute(
            """SELECT count(DISTINCT f.item_id), count(a.blob) FROM ix.item_flags f
               LEFT JOIN attachments a ON a.item_id = f.item_id AND a.inline = 0 AND a.embedded_item_id IS NULL
               WHERE f.conv IN (SELECT value FROM json_each(?))""", (arg,)).fetchone()
        return {"convs": n, "emails": int(emails or 0), "atts": int(atts or 0), "tokens": int(prompt + output),
                "cost": round(cost, 2), "minutes": max(1, math.ceil((prompt + output) / rate)),
                "deep": self.deep(), "read": len(tried)}

    def deep(self) -> bool:
        """In depth was chosen: everything is read and sent (units.build_units deep)."""
        return self.store.get("depth") == "deep"

    def newest(self) -> bool:
        """No email held the words of the question: the newest conversations were read in their place."""
        return bool(self.store.get(NEWEST))

    def answer_counts(self) -> tuple[int, int]:
        """(matching conversations, conversations read) of a written answer."""
        total = int(self.store.get("answer_total") or 0)
        read = len({u.conv for u in self.store.units("read")})
        return max(total, read), read

    def answer_budget(self) -> int:
        total, room = self.answer_room()
        overhead = llm.estimate_tokens(prompts.ANSWER_SYSTEM + json.dumps(prompts.answer_schema())) + \
            llm.estimate_tokens(str(self.store.get("request", "") or "")) + 200
        return max(600, total - room - overhead)

    def answer_units(self, ranked: list, budget: int, used: int = 0) -> list:
        """Cut these conversations into units, best first, as many as fit in `budget` tokens (`used` already
        taken); keeps the units and returns the conversations kept."""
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
            r.status = "unit"
            kept.append(r)
            used += sum(u.est_tokens for u in new_units)
            self.store.add_units(new_units, blocks, metas)
            keep_left_out(self.store, left, [u.unit_id for u in new_units])
            if used >= budget:
                break
        return kept

    def answer_more(self, task: Task) -> None:
        """"read more" after a written answer: the next most relevant conversations (the search again, less those
        already tried), as many as fit in one request, read with the answer so far, which the AI merges with."""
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
        """(tokens one answer request may hold, its answer room): bigger on a paid plan."""
        room = askread.max_output(self.limits, getattr(self.provider, "output_cap", None))
        total = max(self.limits.max_request_tokens, ANSWER_PAID_REQUEST) if self._paid() \
            else self.limits.max_request_tokens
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
            kept = self.answer_units(result.ranked[:ANSWER_CONVS], self.answer_budget())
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
        for _ in range(3):
            unit_dicts = [askread._unit_dict(self.store, u) for u in todo]
            system, schema = prompts.ANSWER_SYSTEM, prompts.answer_schema()
            user = prompts.answer_user(request, self.today, unit_dicts, owner,
                                       earlier=str(earlier.get("text") or "") if earlier else "")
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
        text = " ".join(text.split())[:prompts.MAX_ANSWER_CHARS]
        failed = not text                     # refused, cut off or unreadable: said so, not "answered"
        text = text or NO_ANSWER
        parts, cited = [], []
        for p in (data.get("points") if isinstance(data.get("points"), list) else [])[:prompts.MAX_POINTS]:
            if not isinstance(p, dict) or not isinstance(p.get("text"), str) or not p["text"].strip():
                continue
            ids = [sent_ids[c] for c in (p.get("cites") or []) if isinstance(c, str) and sent_ids.get(c) is not None]
            ids = list(dict.fromkeys(ids))
            if not ids:
                continue                       # a fact no sent email shows is left out (never shown as found)
            parts.append({"text": " ".join(p["text"].split())[:300], "src": [{"item_id": i} for i in ids[:10]]})
            cited += ids
        shown = list(dict.fromkeys(cited)) or sorted({i for i in sent_ids.values() if i is not None})
        if not cited and self.newest():
            # the newest conversations stood in for words no email holds: none of their emails is shown as
            # the answer's, unless the AI quoted it
            shown = []
        if earlier is not None:
            if failed:          # the next conversations gave no answer: the answer stays as it was
                text, parts = str(earlier["text"]), list(earlier.get("parts") or [])
            else:
                parts = (list(earlier.get("parts") or []) + parts)[:2 * prompts.MAX_POINTS]
            shown = list(dict.fromkeys([*(earlier.get("items") or _part_items(earlier)), *shown]))
        rows, metas = mails.rows_for_items(self.conn, shown, tz_min=textutil.tz_minutes(self.store.get("tz_min")))
        for r, rid in zip(rows, self.store.row_ids_for([[r.row_key] for r in rows]), strict=True):
            r.row_id = rid
        self.store.replace_rows(rows, [])
        self.store.add_items_meta(metas)
        self.store.put("columns", self.plan.columns)
        read = {t.unit_id for t in todo}
        for u in self.store.units():
            if u.unit_id in read:
                # the next conversations of "read more" that gave no answer are not read: tried again next time
                self.store.set_unit_status(u.unit_id, "failed" if earlier is not None and failed else "read")
            elif u.status == "unread":            # dropped to fit the request: not read, and said so
                self.store.set_unit_status(u.unit_id, "failed")
        emails = len({i for i in sent_ids.values() if i is not None})
        convs = len({u.conv for u in todo})
        answer = {"text": text, "parts": parts, "convs": convs, "emails": emails, "quoted": len(set(cited)),
                  "failed": failed, "items": shown}
        if earlier is not None:
            answer.update(convs=int(earlier.get("convs") or 0) + (0 if failed else convs),
                          emails=int(earlier.get("emails") or 0) + (0 if failed else emails),
                          quoted=int(earlier.get("quoted") or 0) + (0 if failed else len(set(cited))),
                          failed=False, failed_more=failed)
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
                                   lambda: getattr(self.provider, "output_cap", None))
            elif task.kind == "refine":
                refine.run_ai_refine(self.store, task, self.call, self.plan)
            elif task.kind == "ops":
                refine.enqueue_ai_ops(self.store, list(task.payload.get("ops") or []), self.plan, self.limits)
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

    def read_more(self, task: Task) -> None:
        try:
            n = int(task.payload.get("n") or 50)
        except (TypeError, ValueError):
            n = 50
        n = max(1, min(n, 2000))
        self.store.put("cap", int(self.store.get("cap", self.limits.max_units) or 0) + n)
        more = self.store.ranked("over_cap", limit=n)
        self.store.set_ranked_status([r.conv for r in more], "queued")
        if self.store.get("stopped"):
            self.store.put("stopped", False)
            self.store.release_held()
        self.store.finish_task(task.task_id, "done")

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
            label = LABEL_PAUSED_BUSY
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
        seconds = max(minutes * 60, math.ceil(len(calls) * self.call_seconds()))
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
        return bool(self.limiter is not None and self.limiter.paid)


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


def _build_mails(store: AskStore, ask_dir: Path, conn, set_state: Callable[..., None] | None = None,
                 today: date | None = None) -> None:
    """A list of emails (route "mails"), counted and listed from the mailbox with no AI."""
    request = str(store.get("request", "") or "")
    plan = store.plan()
    if plan is None or plan.route != "mails":
        plan = mails.plan_for(request, conn, today or date.today()) or askplan.mails_plan(None)
    within = store.get("within_items")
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
    try:
        note = left_out_note(left_out(store))
    except Exception as e:          # the label is still right without it
        log.info("left-out counts skipped: %s", type(e).__name__)
        note = None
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
    attachments read only in part}. Counts only."""
    by_unit = store.get(LEFT_OUT) or {}
    out = {"emails": 0, "tracker_rows": 0, "atts": 0, "part": 0}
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
    try:
        return job.run()
    finally:
        job.close()
