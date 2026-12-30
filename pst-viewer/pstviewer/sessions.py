"""Temporary viewing sessions: one per open file, deleted automatically."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import multiprocessing
import re
import secrets
import shutil
import signal
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from . import (askjob, askrules, askstore, config, docsahead, indexdb, llm, memory, preindex, ratelimit, readalong, textutil, worker, workfolder,
               workspace)
from .presence import SLEEP_GAP, pages
from .worker import DISK_FULL, DISK_FULL_HERE, EXIT_DISK, NO_MEMORY_HERE, export_main, ingest_main, read_json, write_json

log = logging.getLogger("pstviewer.sessions")
_ID = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
ASK_ID = re.compile(r"^[A-Za-z0-9_-]{16}$")
_ctx = multiprocessing.get_context("spawn")

# One message for every reason a typed or chosen location cannot be opened, so the answer never tells
# whether a file exists somewhere it should not be read from.
NOT_OPENABLE = ("That file could not be opened. Check that the location is right, that Outlook is closed, "
                "and that you are allowed to read the file.")
NOT_PST = "This is not an Outlook data file (.pst or .ost)."
WRONG_TYPE = "Please choose an Outlook data file ending in .pst or .ost."
DRAINING = ("The viewer is about to be restarted for maintenance, so it is not taking new files right now. "
            "Please try again in a few minutes.")


NO_LIMIT = 10 * 365 * 24 * 3600  # seconds: longer than any viewer runs
SIZE_STEP = 256 * 1024 * 1024   # website space checks round file sizes up to this step


def _state_int(value) -> int:
    """A count read from an ask's state.json: a finite whole number, else 0 (a damaged file never stops a page)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return int(value)


class SessionError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "", extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.extra = extra or {}          # more fields of the JSON answer (counts and times only)


class _NotOpenable(Exception):
    pass


def size_text(n: float) -> str:
    return f"{n / config.GB:.1f} GB" if n >= config.GB else f"{max(1, round(n / config.MB))} MB"


# ---------------------------------------------------------------------- Ask: types and wording
class ProcLike(Protocol):
    """A child the Manager starts and watches: multiprocessing.Process, or a thread stand-in in tests."""
    pid: int | None
    exitcode: int | None

    def start(self) -> None: ...
    def is_alive(self) -> bool: ...
    def join(self, timeout: float | None = None) -> None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


@dataclass
class AskLaunch:
    ask_dir: Path
    session_dir: Path
    ledger: Path
    deadline: float
    ai: dict = field(repr=False)      # holds the API key: never shown, logged or written anywhere
    debug: bool = False


@dataclass
class AiEntry:
    sid: str
    aid: str
    owner: str
    not_before: float = 0.0
    rerun: bool = False               # new tasks arrived while its child was running: run it again afterwards
    yielded: bool = False             # yield.flag already touched in this round
    yielded_at: float = 0.0           # when; a child still running long after it is stopped (stuck in one step)
    turned_out: bool = False          # that child was stopped so that another question could be answered
    resume: bool = False              # Continue was pressed while its stopped child was still exiting
    spent_seen: tuple[int, int] | None = None   # what the ledger counted for this ask, last charged to its browser


@dataclass
class AskInfo:
    """What the Manager keeps in memory about one ask (the rest lives in the ask's folder)."""
    kind: str                         # question | directory | mails (directory and mails need no AI)
    request: str
    created: float
    waiting_index: bool = False       # in state queued_index: released when the pre-index is ready
    turned_out: int = 0               # how often its child was stopped for another question's turn (it goes on from its saved steps)
    shown: str = ""                   # what the person typed, when the question asked is a fuller one built
    #                                   from it and the question before ("and in 2023?")


EXIT_YIELD = askjob.EXIT_YIELD
MAX_TURNED_OUT = 2                # a question stopped for turns this often is stuck in one step: it is told so
# how long a child asked to stop after its batch may take to do so; one AI call with its retries and waits fits
YIELD_GRACE_S = max(300.0, 4 * config.AI_TIMEOUT_SECONDS + 120)
ACTIVE_STATES = frozenset({"queued_index", "queued", "planning", "searching", "reading", "paused"})
FINAL_STATES = frozenset({"done", "partial", "failed"})
RERUN_TASKS = ("refine", "ops", "replan", "read_more", "extract")
MAX_REQUEST_CHARS = 1000

LABEL_AUTH = "Ask is switched off: the AI service refused this site's key. Tell whoever runs this site."
LABEL_TLS = "Ask cannot check the AI service's certificate from this computer. Tell whoever runs this site."
LABEL_INTERNAL = "Something went wrong while answering. Your partial results are kept."
BROKEN_LABELS = {"auth": LABEL_AUTH, "tls": LABEL_TLS}
LABEL_DIRECTORY = "Listing everyone in this mailbox…"
LABEL_MAILS = "Listing the emails…"
LABEL_FILES = "Listing the attachments…"
_STATIC_LABELS = {"directory": LABEL_DIRECTORY, "mails": LABEL_MAILS, "files": LABEL_FILES}
WHY_STOPPED = "Stopped by you."
WHY_ENDING = "This mailbox session is ending."
ONE_ACTIVE_ASK = ("You already have a question being answered, perhaps in another file you have open. Stop it "
                  "there, or wait for it to finish.")
# the same, when that question is in this file's own chat: never "another file" (r4-product-6)
ONE_ACTIVE_ASK_HERE = ("A question above is still being answered. Wait for it to finish, or stop it, then ask this "
                       "one.")
QUEUE_FULL = "Too many questions are waiting for the AI service right now. Please try again in a few minutes."
STATIC_BUSY = "A list is still being made for you. Please wait until it is ready, then try again."
SHARE_LABEL = "Paused: you have used your share of today's AI allowance on this site."


def _one_active(busy_sid: str, sid: str) -> str:
    """Why another question cannot start now: one in this file's own chat, or one perhaps in another file."""
    return ONE_ACTIVE_ASK_HERE if busy_sid == sid else ONE_ACTIVE_ASK


def _in_words(seconds: float) -> str:
    """"in about 3 hours", "in about 20 minutes": when a share of the allowance is free again."""
    minutes = max(1, int(round(seconds / 60)))
    if minutes < 90:
        return f"in about {minutes} minute{'s' if minutes != 1 else ''}"
    hours = int(round(minutes / 60))
    return f"in about {hours} hour{'s' if hours != 1 else ''}"


def share_message(reset_at: float, now: float) -> str:
    return ("You have used your share of today's AI allowance on this site, which everyone here shares. You can "
            f"ask the AI again {_in_words(reset_at - now)}. Lists of emails and people still work.")


def _user_keys(owner: str, client: str) -> list[str]:
    """The ledger keys of one browser and one network address: hashed, so the ledger holds neither."""
    keys = ["o:" + hashlib.sha256(owner.encode()).hexdigest()[:24]] if owner else []
    if client and client != "?":
        keys.append("ip:" + hashlib.sha256(client.encode()).hexdigest()[:24])
    return keys


ASK_GONE = "This question is no longer available. It may have been deleted."

def index_stage_words(stage: object) -> str:
    """A pre-index stage (preindex.build's progress names) in words for the Ask panel."""
    return preindex.STAGE_LABELS.get(str(stage or ""), "getting ready")


def index_label(status: dict) -> str:
    total = int(status.get("total") or 0)
    if status.get("state") == "building" and total:
        done = min(int(status.get("done") or 0), total)
        return (f"Preparing this mailbox for questions: {index_stage_words(status.get('stage'))} "
                f"({done:,} of {total:,})…")
    return "Preparing this mailbox for questions…"


PREINDEX_KILL_AFTER_S = 15          # a pre-index told to stop that is still running this much later is killed


# index/status.json keeps a short code; staff see these words (spec 7.3 showed the code itself).
INDEX_FAILED_WHY = {
    "memory": "the server ran out of memory. Tell whoever runs this site",
    "disk": "the server's disk is full. Tell whoever runs this site",
    "docs": "reading the attachments went wrong",
    "time limit": "it took too long",
    "no progress": "it stopped making progress",
}


def index_failed_label(code: str) -> str:
    why = INDEX_FAILED_WHY.get(code or "", "something went wrong")
    return f"Could not prepare this mailbox for questions: {why}. Searching and reading the emails still work."


def queued_label(ahead: int) -> str:
    if ahead <= 0:
        return "Starting…"
    return f"Waiting for the AI service: {ahead} question{'' if ahead == 1 else 's'} ahead of yours."


def partial_label(state: dict, why: str) -> str:
    total = int(state.get("total") or 0)
    if not total:
        return why
    return f"Read {int(state.get('done') or 0):,} of {total:,} matching conversation{'' if total == 1 else 's'}. {why}"


def _tag(aid: str) -> str:
    """How an ask id appears in logs."""
    return hashlib.sha256(aid.encode()).hexdigest()[:8]


def _debug() -> bool:
    """Tracebacks in the Ask children: decided here, never by the children themselves."""
    return config.MODE == "local" and bool(config.ASK_DEBUG)


def _preindex_opts() -> dict:
    """preindex.PreindexOptions fields, decided by the server."""
    return {"workers": config.PREINDEX_WORKERS or max(1, min(4, (os.cpu_count() or 2) - 1)),
            "doc_seconds": float(config.DOC_SECONDS), "doc_memory_gb": float(config.DOC_MEMORY_GB),
            "pdf_pages": int(config.PREINDEX_PDF_PAGES),
            "ocr_seconds": float(config.OCR_SECONDS) if config.OCR else 0.0}


def _launch_ask(job: AskLaunch) -> ProcLike:
    return _ctx.Process(target=worker.ask_main,
                        args=(str(job.ask_dir), str(job.session_dir), str(job.ledger), job.deadline, job.ai, job.debug, config.MODE),
                        name=f"pstv-ask-{_tag(job.ask_dir.name)}", daemon=True)


def _launch_preindex(session_dir: Path, opts: dict, debug: bool) -> ProcLike:
    return _ctx.Process(target=worker.preindex_main, args=(str(session_dir), opts, debug),
                        name=f"pstv-index-{session_dir.name[:6]}", daemon=True)


def _launch_ahead(session_dir: Path, opts: dict, debug: bool) -> ProcLike:
    return _ctx.Process(target=worker.ahead_main, args=(str(session_dir), opts, debug), name=f"pstv-ahead-{session_dir.name[:6]}", daemon=True)


def _stop_proc(p, wait: float) -> bool:
    """Stop a child: SIGTERM, then SIGKILL after `wait` seconds. True when it had to be killed."""
    if p is None or not p.is_alive():
        return False
    p.terminate()
    p.join(wait)
    if not p.is_alive():
        return False
    p.kill()
    p.join(1)
    return True


@dataclass
class Session:
    id: str
    owner: str
    filename: str
    length: int
    dir: Path
    client: str = ""                  # network address (or /64) that created it, for per-address limits
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    last_progress: float = field(default_factory=time.time)   # last time upload data arrived
    offset: int = 0
    state: str = "uploading"          # uploading -> queued -> processing -> ready | failed
    message: str = ""
    proc: object = None
    started: float | None = None
    finished: float | None = None
    progress_sig: tuple | None = None
    progress_at: float = 0.0
    exports: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Set when the original file is read where it is (local mode or the IT import folder).
    # Such a file belongs to the user: it is never written to, moved or deleted.
    original: Path | None = None
    # An upload in the reader's order, so it can be read while it comes in (readalong.py); None: from first to last.
    plan: readalong.Plan | None = None
    marks: readalong.Marks | None = None
    along: bool = False               # its reader was started before the upload was complete
    along_failed: bool = False        # ... and failed: the file is read in the ordinary way once it is all there
    read_whole: bool = False          # ... and has read everything already
    ahead: ProcLike | None = None     # reads the attached files while the reader reads the emails (docsahead.py)
    # Ask: the pre-index (built the first time someone opens Ask) and the questions about this file.
    preindex: ProcLike | None = None
    index_wanted: bool = False
    index_attempts: int = 0
    index_ready: bool = False
    index_started: float = 0.0
    index_reset: bool = False         # stopped to make room for a reader: built again from scratch later
    index_sig: tuple | None = None    # the pre-index's last progress, and when it changed (the stall watch)
    index_progress_at: float = 0.0
    index_stopping: float = 0.0       # when it was told to stop (killed if it has not ended a while later)
    index_why: str = ""               # why the watch stopped it: kept in status.json as the failure's code
    ask_proc: ProcLike | None = None  # the AI child, when it is answering one of this file's questions
    ask_running: str | None = None
    ask_started: float = 0.0
    packed: bool = False              # its content is stored packed (.ost of Outlook 2013 and later)
    slept: float = 0.0                # how long the computer was asleep since the file was opened: it does not count
    asks: dict[str, AskInfo] = field(default_factory=dict)

    @property
    def in_place(self) -> bool:
        return self.original is not None

    @property
    def source(self) -> Path:
        return self.original if self.original is not None else self.dir / "source.pst"

    def drop_copy(self) -> None:
        """Delete the uploaded copy (never an original opened in place). Best effort: on Windows the file
        may still be open for a moment; the janitor tries again later."""
        if self.original is None:
            try:
                (self.dir / "source.pst").unlink(missing_ok=True)
            except OSError:
                pass

    @property
    def space_factor(self) -> float:
        if not self.in_place:
            return config.SPACE_FACTOR
        return config.SPACE_FACTOR_PACKED if self.packed else config.SPACE_FACTOR_IN_PLACE

    @property
    def db_path(self) -> Path:
        return self.dir / "mail.db"

    def hard_end(self) -> float:
        return self.created + self.slept + (config.MAX_HOURS * 3600 if config.MAX_HOURS > 0 else NO_LIMIT)

    def expires_at(self) -> float:
        hard = self.hard_end()
        if self.state == "uploading":
            # an upload that stops sending data is removed, whatever else the browser does
            return min(self.last_progress + config.UPLOAD_STALL_MINUTES * 60, hard)
        if self.state in ("queued", "processing"):
            return hard
        idle = config.IDLE_MINUTES * 60
        if pages.open():                    # the desktop app: a page is open, though the browser may have put it to sleep
            idle = max(idle, config.SILENT_HOURS * 3600)
        return min(self.last_seen + idle, hard)

    def shift(self, gap: float, now: float) -> None:
        """The computer was asleep for `gap` seconds: nothing that is measured in time counts them."""
        self.slept += gap
        for name in ("last_seen", "last_progress", "started", "progress_at", "index_started", "index_progress_at", "index_stopping",
                     "ask_started"):
            t = getattr(self, name)
            if t:
                setattr(self, name, min(now, t + gap))
        for e in self.exports.values():
            e["created"] = min(now, e["created"] + gap)


class Manager:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.queue: deque[str] = deque()
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.run: workfolder.Run | None = None
        self.app_dir: Path | None = None
        self._last_watch = 0.0
        self._beat = time.time()                 # when the scheduler or the janitor last had a turn (_awake)
        # Ask. Up to _ai_slots() AI children at once on the whole server, at most one per browser (its questions
        # are answered one after another); the queue and the running entries change under self.lock.
        self.ai_queue: list[AiEntry] = []
        self.ai_broken: str | None = None        # "auth" | "tls" once the AI service refused us; cleared by a restart
        self.ask_launcher: Callable[[AskLaunch], ProcLike] = _launch_ask
        self.preindex_launcher: Callable[[Path, dict, bool], ProcLike] = _launch_preindex
        self.ahead_launcher: Callable[[Path, dict, bool], ProcLike] = _launch_ahead
        self._ai_running: dict[str, AiEntry] = {}   # ask id -> the entry whose child is running
        self._spent_seen: tuple[int, int] | None = None   # the ledger's spent counter, last charged to an ask
        self._static_builds: dict[str, str] = {}   # owner -> the ask whose list is being made for that browser

    @property
    def _ai_entry(self) -> AiEntry | None:
        """The running entry when one child runs (the earliest started when several do), else None."""
        running = getattr(self, "_ai_running", None) or {}
        return next(iter(running.values()), None)

    @_ai_entry.setter
    def _ai_entry(self, e: AiEntry | None) -> None:
        self._ai_running = {} if e is None else {e.aid: e}

    # ------------------------------------------------------------------ lifecycle
    @property
    def root(self) -> Path:
        if self.run is None or self.run.closed:
            raise SessionError("The viewer is not running.", 503)
        return self.run.path

    def attach(self, run: workfolder.Run) -> None:
        self.run = run
        self.app_dir = run.app

    def start(self) -> None:
        if self.run is None or self.run.closed:
            self.attach(workfolder.start_run(workfolder.ensure_app_dir(config.WORK_DIR)))
        flag = workfolder.drain_flag(self.app_dir)
        if flag is not None:
            try:
                flag.unlink(missing_ok=True)   # a fresh start takes new files again
            except OSError:
                pass
        self.ai_broken = None
        self._beat = time.time()
        self._stop.clear()
        self._threads = []
        for target, name in ((self._scheduler, "pstv-scheduler"), (self._janitor, "pstv-janitor")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, wait: float = 5) -> None:
        """Stop every job and delete every temporary file of this copy. Safe to call more than once."""
        self._stop.set()
        with self.lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
            self.queue.clear()
            self.ai_queue.clear()
            self._ai_running.clear()
        for s in sessions:
            self._kill(s, wait)
        if self.run is not None:
            self.run.close()

    def shutdown_now(self) -> None:
        """For atexit and the Windows console-close handler: quick, and never raises."""
        try:
            self.stop(wait=1)
        except Exception:
            pass

    def draining(self) -> bool:
        flag = workfolder.drain_flag(self.app_dir)
        return flag is not None and flag.exists()

    def health_counts(self) -> dict:
        """Counts for /healthz, read without self.lock (a request holding it must not stall the health check).
        A copy of the sessions is taken at once; a change made meanwhile only makes it try again."""
        for _ in range(5):
            try:
                states = [s.state for s in tuple(self.sessions.values())]
                break
            except RuntimeError:          # the dict changed size while it was copied
                continue
        else:
            states = []
        return {"files_open": len(states), "queue": len(self.queue),
                "busy": sum(1 for st in states if st in ("uploading", "queued", "processing"))}

    # ------------------------------------------------------------------ capacity
    def _free(self) -> int | None:
        """None: the disk does not say (a drive that is away for a moment)."""
        try:
            where = self.run.path if self.run is not None and not self.run.closed else config.WORK_DIR
            return shutil.disk_usage(where).free
        except OSError:
            return None

    def free_bytes(self) -> int:
        return self._free() or 0

    def _disk_low(self, share: float = 1.0) -> bool:
        """Less room than is kept free. Not known is no full disk: a reading was stopped and called that when only the question had failed."""
        free = self._free()
        return free is not None and free < config.DISK_RESERVE_GB * config.GB * share

    def _own_bytes(self) -> int:
        """Disk space taken by this viewer's own files (uploads and what was read from them)."""
        total, stack = 0, [str(self.root)]
        while stack:
            try:
                with os.scandir(stack.pop()) as entries:
                    for e in entries:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                stack.append(e.path)
                            elif e.is_file(follow_symlinks=False):
                                total += e.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
            except OSError:
                pass
        return total

    def max_ever_bytes(self, factor: float | None = None) -> int | None:
        """The largest file this viewer could take with none of its own files open: the space it may use is what is
        free plus what its own files take. Other programs' data, and space that only the system may use, do not
        count. 0 = no file can ever fit; None = unknown."""
        try:
            where = self.run.path if self.run is not None and not self.run.closed else config.WORK_DIR
            free = shutil.disk_usage(where).free
        except OSError:
            return None
        room = free + self._own_bytes() - int(config.DISK_RESERVE_GB * config.GB)
        return max(0, int(room / (config.SPACE_FACTOR if factor is None else factor)))

    def _reserved(self) -> int:
        """Space still needed by files that are uploading or being read. An upload holds space only for what
        has actually arrived (to read it later), never for data that has not been sent yet."""
        total = 0
        for s in self.sessions.values():
            if s.state == "uploading":
                total += int(s.offset * (s.space_factor - 1))
            elif s.state in ("queued", "processing"):
                used = 0 if s.in_place else s.offset
                total += max(0, int(s.length * s.space_factor) - used)
            if s.index_wanted and not s.index_ready and s.state == "ready":
                total += int(0.1 * s.length)     # attachment text kept by the Ask pre-index
        return total

    def available_bytes(self) -> int:
        with self.lock:
            reserved = self._reserved()
        return self.free_bytes() - reserved - int(config.DISK_RESERVE_GB * config.GB)

    def has_room(self, nbytes: int) -> bool:
        """Is there space to store (and later read) nbytes more of an upload?"""
        return self.available_bytes() >= int(nbytes * config.SPACE_FACTOR)

    def capacity_for(self, length: int, factor: float | None = None) -> tuple[bool, str, int, str]:
        """(ok, message, HTTP status, code): 413 "too_big" when the file can never fit here, 507 "no_room" when
        there is no room right now. The website never says how much space the server has: only the desktop app
        (the person's own computer) gives numbers."""
        website = config.MODE == "server"
        app_hint = ("Use the PST Viewer desktop app instead: it opens files of any size on your own computer, "
                    "without uploading them.")
        limit = config.max_file_bytes()
        if limit and length > limit:
            if not website:
                return False, f"This file is larger than the {config.MAX_FILE_GB:g} GB limit set for this viewer.", 413, "too_big"
            return False, f"This file is larger than the {config.MAX_FILE_GB:g} GB limit set for this website. {app_hint}", \
                413, "too_big"
        if website and factor is None:
            # Sizes are compared in 256 MB steps, so trying many sizes does not reveal exactly how much space there is.
            length = -(-length // SIZE_STEP) * SIZE_STEP
        need = int(length * (config.SPACE_FACTOR if factor is None else factor))
        available = self.available_bytes()
        if need > available:
            if not website:
                return False, ("There is not enough free space on this computer for this file right now "
                               f"(needs about {size_text(need)}, available {size_text(max(0, available))})."), 507, "no_room"
            ever = self.max_ever_bytes(factor) if factor is None else None
            if ever is not None and length > ever:
                # Waiting will not help: even with nothing else open it would not fit. The desktop app reads it in place.
                return False, f"This file is too big for this website. {app_hint}", 413, "too_big"
            return False, ("The server does not have room for this file right now. Please try again later, or use the "
                           "PST Viewer desktop app: it opens files of any size without uploading them."), 507, "no_room"
        return True, "", 200, ""

    # ------------------------------------------------------------------ sessions
    def _check_limits(self, owner: str, client: str, upload: bool) -> None:
        mine = [s for s in self.sessions.values() if s.owner == owner]
        if len(mine) >= config.MAX_SESSIONS_PER_BROWSER:
            raise SessionError("You already have the maximum number of files open. "
                               "Delete one you no longer need, then try again.", 429)
        if upload and client and config.MAX_UPLOADS_PER_IP > 0:
            pending = sum(1 for s in self.sessions.values() if s.client == client and s.state == "uploading")
            if pending >= config.MAX_UPLOADS_PER_IP:
                raise SessionError("Too many unfinished uploads are coming from your network right now. "
                                   "Wait for some to finish, or remove them, then try again.", 429)

    def create(self, owner: str, filename: str, length: int, client: str = "", ordered: bool = False) -> Session:
        if length <= 0:
            raise SessionError("The file is empty.")
        if self.draining():
            raise SessionError(DRAINING, 503)
        with self.lock:
            self._check_limits(owner, client, upload=True)
            ok, why, status, code = self.capacity_for(length)
            if not ok:
                raise SessionError(why, status, code)
            sid = secrets.token_urlsafe(24)
            d = self.root / sid
            d.mkdir(mode=0o700)
            (d / "exports").mkdir(mode=0o700)
            d.joinpath("source.pst").touch(mode=0o600)
            s = Session(id=sid, owner=owner, filename=filename[:255] or "mailbox.pst", length=length, dir=d,
                        client=client)
            if ordered and config.READ_ALONG:
                os.truncate(s.source, length)       # the size at once, no space: the parts are written where they belong
                s.plan = readalong.Plan(s.source, length)
                s.marks = readalong.Marks(d, s.plan)
            self.sessions[sid] = s
            log.info("session %s created (upload) size=%d", sid[:6], length)
            return s

    def open_in_place(self, owner: str, path: Path | str, client: str = "") -> Session:
        """Read a file where it is, without copying it. The file is only ever read."""
        from . import triage

        raw = str(path).strip()
        if not raw.lower().endswith((".pst", ".ost")):
            raise SessionError(WRONG_TYPE, 415)
        if self.draining():
            raise SessionError(DRAINING, 503)
        try:
            p = Path(raw).expanduser().resolve(strict=True)
            if not p.is_file() or p.suffix.lower() not in (".pst", ".ost"):
                raise _NotOpenable
            for own in {config.WORK_DIR.resolve() / workfolder.APP_FOLDER,
                        self.app_dir.resolve() if self.app_dir else None} - {None}:
                if p == own or own in p.parents:
                    raise _NotOpenable
            info = triage.inspect(p)
        except (OSError, RuntimeError, ValueError, _NotOpenable):
            raise SessionError(NOT_OPENABLE, 400) from None
        length = info.get("size") or 0
        if length <= 0:
            raise SessionError(NOT_OPENABLE, 400)
        with self.lock:
            for s in self.sessions.values():
                if s.owner == owner and s.original == p and s.state != "failed":
                    return s
            self._check_limits(owner, client, upload=False)
            packed = info.get("version") == 36
            ok, why, status, code = self.capacity_for(
                length, config.SPACE_FACTOR_PACKED if packed else config.SPACE_FACTOR_IN_PLACE)
            if not ok:
                raise SessionError(why, status, code)
            sid = secrets.token_urlsafe(24)
            d = self.root / sid
            d.mkdir(mode=0o700)
            (d / "exports").mkdir(mode=0o700)
            s = Session(id=sid, owner=owner, filename=p.name[:255], length=length, dir=d, original=p, client=client,
                        packed=packed)
            s.offset = length
            (d / "triage.json").write_text(json.dumps(info))
            self.sessions[sid] = s
            if not info.get("ok"):
                s.state = "failed"
                s.message = info.get("message", "This file cannot be opened.")
            else:
                s.state = "queued"
                self.queue.append(sid)
            log.info("session %s opened in place size=%d state=%s", sid[:6], length, s.state)
            return s

    def get(self, sid: str, owner: str | None) -> Session:
        if not sid or not _ID.match(sid):
            raise SessionError("Not found.", 404)
        with self.lock:
            s = self.sessions.get(sid)
        if s is None or owner is None or not secrets.compare_digest(s.owner, owner):
            raise SessionError("This file is no longer available. It may have been deleted automatically.", 404)
        s.last_seen = time.time()
        return s

    def list_for(self, owner: str) -> list[Session]:
        """The home page polls this, so it also counts as the page being open."""
        now = time.time()
        with self.lock:
            mine = sorted((s for s in self.sessions.values() if s.owner == owner), key=lambda s: s.created)
        for s in mine:
            s.last_seen = now
        return mine

    def upload_complete(self, s: Session) -> None:
        with self.lock:
            if s.state != "uploading":
                return
            if s.along and not s.along_failed:          # its reader is at work, or done
                s.state = "processing"
                s.started = s.progress_at = time.time()
                log.info("session %s upload complete, %s", s.id[:6], "read already" if s.read_whole else "being read")
                if s.read_whole:
                    self._read(s)
                return
            s.state = "queued"
            self.queue.append(s.id)
            log.info("session %s upload complete, queued", s.id[:6])

    def fail(self, s: Session, message: str) -> None:
        with self.lock:
            self._failed(s, message, "rejected")

    def _failed(self, s: Session, message: str, why: str) -> None:
        _stop_proc(s.proc, 3)
        s.proc = None
        self._stop_ahead(s)
        s.state = "failed"
        s.message = message
        s.finished = time.time()
        s.last_seen = max(s.last_seen, s.finished)
        self._clear(s)
        log.info("session %s failed (%s)", s.id[:6], why)

    @staticmethod
    def _clear(s: Session) -> None:
        """After a failure keep only what explains it (triage.json); everything read so far is deleted."""
        try:
            children = list(s.dir.iterdir())
        except OSError:
            return
        for c in children:
            if c.name == "triage.json":
                continue
            try:
                if c.is_dir() and not c.is_symlink():
                    shutil.rmtree(c)
                else:
                    c.unlink()
            except OSError:
                pass

    def delete(self, s: Session, reason: str = "removed") -> None:
        with self.lock:
            self.sessions.pop(s.id, None)
            try:
                self.queue.remove(s.id)
            except ValueError:
                pass
        self._kill(s)
        shutil.rmtree(s.dir, ignore_errors=True)
        log.info("session %s deleted (%s)", s.id[:6], reason)

    def _kill(self, s: Session, wait: float = 5) -> None:
        self._stop_ahead(s, wait)
        procs = [s.proc] + [e.get("proc") for e in s.exports.values()]
        for p in procs:
            _stop_proc(p, wait)
        if _stop_proc(s.preindex, wait):
            # Its SIGTERM handler did not get to close the document readers: stop their process groups here.
            self._kill_docworkers(s)
        _stop_proc(s.ask_proc, wait)
        with self.lock:
            self.ai_queue[:] = [e for e in self.ai_queue if e.sid != s.id]
            for aid in [aid for aid, e in self._ai_running.items() if e.sid == s.id]:
                del self._ai_running[aid]

    # ------------------------------------------------------------------ jobs
    def _running(self) -> int:
        return sum(1 for s in self.sessions.values() if s.state == "processing")

    def _scheduler(self) -> None:
        while not self._stop.wait(0.5):
            try:
                self._awake()
                self._tick()
            except Exception:
                log.exception("scheduler error")

    def _exit_message(self, code: int | None) -> str:
        if code == EXIT_DISK or self._disk_low():
            return DISK_FULL if config.MODE == "server" else DISK_FULL_HERE
        if code is not None and code < 0:
            return ("Reading stopped unexpectedly: the reading program was stopped, or the computer ran out of "
                    "memory. Please try again. If it happens again, the file may be too large for this computer.")
        return "Reading stopped unexpectedly. The file may be damaged."

    def _finished(self, s: Session) -> None:
        p = s.proc
        p.join(0)
        code = p.exitcode
        s.proc = None
        st = read_json(s.dir / "status.json")
        if st.get("status") == "ready":
            self._read(s)
        elif s.along and not s.along_failed:        # read as it came in, and something went wrong: once more in the ordinary way
            self._start_over(s, code)
            s.state = "queued"
            self.queue.append(s.id)
        else:
            told = st.get("message")
            if config.MODE != "server":     # the reader does not know whose computer it runs on
                told = {"disk": DISK_FULL_HERE, "memory": NO_MEMORY_HERE}.get(st.get("reason"), told)
            self._failed(s, told or self._exit_message(code), f"reader exit code {code}")

    def _read(self, s: Session) -> None:
        """The mailbox is read whole."""
        st = read_json(s.dir / "status.json")
        s.state = "ready"
        s.finished = time.time()
        s.last_seen = max(s.last_seen, s.finished)   # give the person time to come back to it
        s.drop_copy()   # if Windows still held it when the reader tried
        # Prepared for Ask now, not when Ask is first opened. With an access code only people who may use Ask
        # start this heavy job (app.ask_status), so it waits for them.
        if config.PREINDEX_EARLY and config.ask_enabled() and not config.ASK_CODE:
            s.index_wanted = True
        log.info("session %s ready items=%s", s.id[:6], (st.get("stats") or {}).get("items"))

    def _start_over(self, s: Session, code: int | None) -> None:
        """What a reader of a file still coming in made is thrown away; the file itself stays."""
        log.warning("session %s could not be read while it was uploaded (exit code %s): read after the upload", s.id[:6], code)
        s.along_failed = True
        self._stop_ahead(s)
        for name in ("mail.db", "mail.db-wal", "mail.db-shm", "status.json", "progress.json", "blobs", "index"):
            p = s.dir / name
            try:
                shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
            except OSError:
                pass

    def _start_reader(self, s: Session, arriving: int = 0) -> None:
        s.started = s.progress_at = time.time()
        s.progress_sig = None
        p = _ctx.Process(target=ingest_main,
                         args=(str(s.dir), config.WORKER_MEMORY_GB, str(s.original) if s.in_place else None, arriving),
                         name=f"pstv-read-{s.id[:6]}", daemon=True)
        p.start()
        s.proc = p
        self._start_ahead(s)

    def _read_along(self, s: Session) -> None:
        """An upload: its reader starts as soon as the parts that say where everything lies are here."""
        if s.proc is not None and not s.proc.is_alive():
            s.proc.join(0)
            code, s.proc = s.proc.exitcode, None
            if read_json(s.dir / "status.json").get("status") == "ready":
                s.read_whole = True
                log.info("session %s read before its upload ended", s.id[:6])
            else:
                self._start_over(s, code)
        elif s.plan is not None and s.plan.ready and not s.along \
                and sum(1 for x in self.sessions.values() if x.state == "uploading" and x.proc is not None) < config.READ_ALONG:
            s.along = True
            self._start_reader(s, arriving=s.length)
            log.info("session %s reading started while it is uploaded", s.id[:6])

    def _start_ahead(self, s: Session) -> None:
        if not config.PREINDEX_EARLY or not config.ask_enabled() or config.ASK_CODE or s.ahead is not None:
            return
        if sum(1 for x in self.sessions.values() if x.ahead is not None and x.ahead.is_alive()) >= config.PREINDEX_PARALLEL:
            return
        try:
            s.ahead = self.ahead_launcher(s.dir, _preindex_opts(), _debug())
            s.ahead.start()
        except Exception as exc:            # it only saves time
            s.ahead = None
            log.warning("session %s attached files are not read ahead (%s)", s.id[:6], type(exc).__name__)

    def _stop_ahead(self, s: Session, wait: float = 3) -> None:
        p, s.ahead = s.ahead, None
        if _stop_proc(p, wait):
            self._kill_docworkers(s)

    def _stop_job(self, s: Session, message: str, why: str) -> None:
        p = s.proc
        if p is not None and p.is_alive():
            p.terminate()
            p.join(3)
            if p.is_alive():
                p.kill()
                p.join(2)
        s.proc = None
        self._failed(s, message, why)

    def _watch(self, s: Session, now: float) -> None:
        """Stop a reader that takes far too long or stops making progress, so one bad file cannot hold
        a reading slot for hours."""
        if self._disk_low(0.5):
            # stopped in time: a disk filled to the last byte stops everything else that runs there
            self._stop_job(s, DISK_FULL if config.MODE == "server" else DISK_FULL_HERE, "disk space")
            return
        limit = config.job_seconds(s.length)
        if now - (s.started or now) > limit:
            self._stop_job(s, f"Reading this file took longer than {limit // 60} minutes, so it was stopped. "
                              "The file may be damaged, or too large for this "
                              f"{'server' if config.MODE == 'server' else 'computer'}.", "time limit")
            return
        if config.STALL_MINUTES <= 0:
            return
        p = read_json(s.dir / "progress.json")
        sig = (p.get("phase"), p.get("done"), p.get("total"), p.get("errors"))
        if sig != s.progress_sig:
            s.progress_sig, s.progress_at = sig, now
        elif p.get("phase") != "finishing" and now - s.progress_at > config.STALL_MINUTES * 60:
            self._stop_job(s, f"Reading this file made no progress for {config.STALL_MINUTES} minutes, so it was "
                              "stopped. The file may be damaged.", "no progress")

    def _watch_export(self, s: Session, eid: str, e: dict, now: float) -> None:
        limit = config.job_seconds(s.length)
        if now - e["created"] <= limit:
            return
        p = e["proc"]
        p.terminate()
        p.join(3)
        if p.is_alive():
            p.kill()
            p.join(2)
        e["proc"] = None
        try:
            (s.dir / "exports" / f"{eid}.zip").unlink(missing_ok=True)
        except OSError:
            pass
        write_json(s.dir / "exports" / f"{eid}.json", {
            "status": "failed", "message": f"Preparing this download took longer than {limit // 60} minutes, "
                                           "so it was stopped. Try a smaller selection."}, attempts=10)
        log.info("session %s export stopped (time limit)", s.id[:6])

    def _awake(self) -> None:
        """Called every half second, and before anything is thrown away for its age. When the last call is long ago the computer
        was asleep (a closed laptop): nobody could look at a file, and nothing could be read."""
        with self.lock:
            now = time.time()
            gap, self._beat = now - self._beat, now
            if gap > SLEEP_GAP:
                for s in self.sessions.values():
                    s.shift(gap, now)
                pages.slept(gap)
                log.info("the computer was asleep for %d seconds", gap)

    def _tick(self) -> None:
        now = time.time()
        watch = now - self._last_watch >= 5
        if watch:
            self._last_watch = now
        with self.lock:
            for s in list(self.sessions.values()):
                if s.state == "uploading" and s.plan is not None:
                    self._read_along(s)
                if s.state == "processing" and s.proc is not None:
                    if not s.proc.is_alive():
                        self._finished(s)
                    elif watch:
                        self._watch(s, now)
                for eid, e in list(s.exports.items()):
                    p = e.get("proc")
                    if p is None:
                        continue
                    if not p.is_alive():
                        p.join(0)
                        e["proc"] = None
                        if p.exitcode:
                            log.info("session %s export ended exit code %s", s.id[:6], p.exitcode)
                    elif watch:
                        self._watch_export(s, eid, e, now)
                if s.preindex is not None and not s.preindex.is_alive():
                    self._index_finished(s)
                elif s.preindex is not None and watch:
                    self._watch_preindex(s, now)
                if s.ask_proc is not None and not s.ask_proc.is_alive():
                    self._ask_finished(s)
            while self.queue and self._running() < self._reader_slots():
                sid = self.queue.popleft()
                s = self.sessions.get(sid)
                if s is None or s.state != "queued":
                    continue
                s.state = "processing"
                self._start_reader(s)
                log.info("session %s reading started", sid[:6])
            self._start_preindex(now)
            if watch:
                self._release_ready_indexes()
            self._start_ask(now)
            self._take_turns(now)
            if self._ai_running:
                self._charge_ai(now)
                if watch:
                    self._yield_over_share(now)

    def _yield_over_share(self, now: float) -> None:
        """A running ask's browser or address used up its share: its child stops after its batch and the ask
        waits, paused, until the share is free again (_start_ask)."""
        for e in list(self._ai_running.values()):
            s = self.sessions.get(e.sid)
            if e.yielded or s is None or s.ask_proc is None:
                continue
            if self.share_reset_at(e.owner, s.client, now) is None:
                continue
            try:
                (s.dir / "asks" / e.aid / "yield.flag").touch()
                e.yielded, e.yielded_at = True, now
                log.info("ask %s used its share of the allowance: asked to stop for now", _tag(e.aid))
            except OSError:
                pass

    def start_export(self, s: Session, fmt: str, params: dict) -> str:
        if s.state not in ("ready",):
            raise SessionError("Please wait until the file has been read completely.", 409)
        with self.lock:
            running = sum(1 for x in s.exports.values() if x.get("proc") is not None and x["proc"].is_alive())
            if running >= 1:
                raise SessionError("A download is already being prepared for this file. Please wait for it to finish.", 409)
            free = self.available_bytes()
            used = sum(f.stat().st_size for f in s.dir.rglob("*") if f.is_file())
            if free < used:
                raise SessionError("There is not enough free space on "
                                   f"{'the server' if config.MODE == 'server' else 'this computer'} to prepare this download.", 507)
            eid = secrets.token_urlsafe(12)
            p = _ctx.Process(target=export_main,
                             args=(str(s.dir), eid, fmt, params, _title(s.filename), config.WORKER_MEMORY_GB, config.MODE),
                             name=f"pstv-export-{eid[:6]}", daemon=True)
            s.exports[eid] = {"proc": p, "format": fmt, "created": time.time()}
            p.start()
            log.info("session %s export started format=%s", s.id[:6], fmt)
            return eid

    # ------------------------------------------------------------------ Ask: public methods
    # Holder rule (spec 3.4): the Manager writes an ask's state.json and events only while no AI child and no
    # directory build holds that ask, and only under self.lock.
    def want_index(self, sid: str) -> dict:
        """Ask was opened on this file: build its pre-index when there is room (see _start_preindex)."""
        s = self._ask_session(sid)
        if config.ask_enabled():
            with self.lock:
                s.index_wanted = True
        return indexdb.build_status(s.dir)

    def start_ask(self, sid: str, owner: str, request: str, kind: str = "question", *,
                  tz_min: int = 0, shown: str = "", depth: str = "moderate",
                  earlier: str | None = None, plan: askstore.Plan | None = None, ask_first: bool = False,
                  rules: list[str] | None = None) -> tuple[str, str]:
        """Create an ask and start it with no other call. Returns (aid, state). `earlier`: the ask this question
        was typed after (a follow-up asked as a new question), whose answer it may refer to. `plan`: the plan it is
        answered by, already decided (no PLAN call; kept before it is queued). A directory ask returned in state
        "searching" is built by the caller with build_directory (the index is ready). `tz_min` is the user's time
        zone (minutes east of UTC): email dates in the answer are days of that zone. `depth` "deep" reads every
        conversation of the mailbox, not only those the search finds ("moderate"). `ask_first`: the user can be
        asked what an unclear list should be before it is read (askbrief). `rules`: what the user told Ask to go by in
        earlier chats, as their browser keeps it (askrules)."""
        if kind != "question" and kind not in askstore.STATIC_KINDS:
            raise SessionError("Unknown kind of question.", 400)
        request = (request or "").strip()
        if not request or len(request) > MAX_REQUEST_CHARS:
            raise SessionError(f"Please type a question of at most {MAX_REQUEST_CHARS:,} characters.", 400)
        s = self._ask_session(sid)
        if s.state != "ready":
            raise SessionError("Please wait until the file has been read completely.", 409)
        with self.lock:
            now = time.time()
            self._check_new_ask(s, owner, kind, now)
        # ask.db is made outside self.lock: every request and the scheduler take that lock, and a slow disk must
        # not hold them all up. The checks are made again when the ask is registered.
        aid = secrets.token_urlsafe(12)
        ask_dir = s.dir / "asks" / aid
        try:
            ask_dir.parent.mkdir(mode=0o700, exist_ok=True)
            ask_dir.mkdir(mode=0o700)
            self._create_store(ask_dir, request, kind, now, tz_min, shown, depth, earlier, plan, ask_first,
                               askrules.clean(rules))
        except (OSError, sqlite3.Error) as exc:
            shutil.rmtree(ask_dir, ignore_errors=True)
            self._check_still_open(s)
            log.warning("session %s ask not created (%s)", s.id[:6], type(exc).__name__)
            raise SessionError("The question could not be started. The server may be out of disk space.",
                               507) from None
        with self.lock:
            try:
                self._check_still_open(s)
                now = time.time()
                self._check_new_ask(s, owner, kind, now)   # another ask may have been registered meanwhile
            except SessionError:
                shutil.rmtree(ask_dir, ignore_errors=True)
                self._remove_if_gone(s)
                raise
            s.asks[aid] = AskInfo(kind=kind, request=request, created=now, shown=shown)
            s.index_wanted = True
            if not self._index_ready(s):
                state = self._wait_index(s, aid)
            elif kind in askstore.STATIC_KINDS:
                self._set_state(ask_dir, "searching", _STATIC_LABELS[kind])
                state = "searching"
            else:
                self._enqueue(s, aid)
                state = "queued"
        log.info("session %s ask %s created (%s)", s.id[:6], _tag(aid), kind)
        return aid, state

    def build_static(self, sid: str, aid: str, *, wait: bool = False) -> str:
        """Build an ask that needs no AI (a directory or a list of emails) now. The calling thread is the ask's
        holder until it returns. One list is made at a time per browser (each reads the whole mailbox, in the web
        process): while another is being made, this ask is taken back and SessionError "busy" (429) raised, or,
        with wait (an ask released by its pre-index, which nobody waits on), its turn is waited for."""
        s = self._ask_session(sid)
        while True:
            with self.lock:
                ask_dir = self._check_aid(s, aid)
                if s.owner not in self._static_builds:
                    self._static_builds[s.owner] = aid
                    break
                if not wait:
                    s.asks.pop(aid, None)            # never started: nothing of it is left behind
            if not wait:
                shutil.rmtree(ask_dir, ignore_errors=True)
                log.info("ask %s refused: another list is being made for this browser", _tag(aid))
                raise SessionError(STATIC_BUSY, 429, "busy")
            if self._stop.wait(0.2):
                return "failed"
        try:
            try:
                askjob.run_static(ask_dir, s.dir)
            except Exception as exc:
                log.warning("ask %s build without AI failed (%s)", _tag(aid), type(exc).__name__)
                if ask_dir.is_dir():
                    self._fail(ask_dir, "internal", LABEL_INTERNAL)
            return askstore.AskStore.read_state(ask_dir).get("state") or "failed"
        finally:
            with self.lock:
                if self._static_builds.get(s.owner) == aid:
                    del self._static_builds[s.owner]

    build_directory = build_static

    def enqueue_ask(self, sid: str, aid: str, not_before: float = 0.0) -> None:
        """New work was added to an ask (a refine or follow-up task): run its child for it."""
        s = self._ask_session(sid)
        with self.lock:
            self._check_aid(s, aid)
            self._check_enqueue(s, aid)
            # a list made without the AI stays shown as it is (done) while the AI makes a typed change to it,
            # also one asked as a question ("everyone except acmetalent")
            self._enqueue(s, aid, not_before, write=not self._is_list(s, aid))

    def note_counts(self, sid: str, aid: str, counts: dict, label: str | None = None) -> None:
        """A change made here (a deleted row, a filter, Undo) changed the table: the progress line and History
        show its current row counts. Only for a finished ask that no child holds (a child writes its own)."""
        s = self._ask_session(sid)
        with self.lock:
            ask_dir = self._check_aid(s, aid)
            running = s.ask_running == aid and not self._only_exiting(s, aid)
            if running or any(e.aid == aid for e in self.ai_queue):
                return
            st = askstore.AskStore.read_state(ask_dir)
            if st.get("state") not in ("done", "partial"):
                return
            rows, review = int(counts.get("answer") or 0), int(counts.get("review") or 0)
            fields: dict = {"rows": rows, "review": review, "outside": int(counts.get("outside") or 0)}
            if st.get("state") == "done" and str(st.get("label") or "").startswith("Done: read "):
                fields["label"] = askjob.done_label(_state_int(st.get("convs")), rows, review)
            elif st.get("state") == "done" and label:
                fields["label"] = label           # a list of emails, as its table is now
            askstore.AskStore.write_state(ask_dir, **fields)

    def check_enqueue(self, sid: str, aid: str) -> bool:
        """Raise the refusal enqueue_ask would give, without queueing: app.py asks this before it adds a task,
        so a refused change leaves no task behind. True when the ask already has a child running or queued."""
        s = self._ask_session(sid)
        with self.lock:
            self._check_aid(s, aid)
            return self._check_enqueue(s, aid)

    def _check_enqueue(self, s: Session, aid: str) -> bool:
        """A finished ask taking new AI work obeys the same rules as a new question: one active question per
        browser and a bounded queue. An ask already running or queued just takes the work along (True)."""
        if self.ai_broken:
            raise SessionError(BROKEN_LABELS[self.ai_broken], 503, "ai_broken")
        info = s.asks.get(aid)
        if s.ask_running == aid or any(e.aid == aid for e in self.ai_queue) or (info and info.waiting_index):
            return True
        self._check_share(s.owner, s.client, time.time())
        busy = self._owner_busy(s.owner, except_aid=aid)
        if busy:
            raise SessionError(_one_active(busy, s.id), 409, "busy")
        if len(self.ai_queue) >= config.AI_QUEUE_MAX:
            raise SessionError(QUEUE_FULL, 429, "queue_full")
        return False

    def stop_ask(self, sid: str, aid: str) -> str:
        """"stopping" when a child is reading (it finishes its batch first), else "partial" at once."""
        s = self._ask_session(sid)
        with self.lock:
            ask_dir = self._check_aid(s, aid)
            if s.ask_running == aid and s.ask_proc is not None:
                try:
                    (ask_dir / "stop.flag").touch()
                except OSError:
                    pass
                return "stopping"
            info = s.asks[aid]
            current = askstore.AskStore.read_state(ask_dir)
            if info.kind in askstore.STATIC_KINDS or current.get("state") in FINAL_STATES:
                return current.get("state") or "partial"
            if askjob.settle_list(ask_dir, WHY_STOPPED):
                # a list waiting to be narrowed: it stays the whole list, and says it was not narrowed
                self._drop_entry(aid)
                info.waiting_index = False
                return "done"
            # Hold first: if ask.db cannot be written the ask stays queued, rather than leaving the queue while
            # its state still says it is waiting.
            self._hold(ask_dir)
            self._set_state(ask_dir, "partial", partial_label(current, WHY_STOPPED), kind="partial")
            self._drop_entry(aid)
            info.waiting_index = False
        log.info("ask %s stopped while waiting", _tag(aid))
        return "partial"

    def continue_ask(self, sid: str, aid: str) -> str:
        """Undo a Stop: release the held reading tasks and queue the ask again. Returns the new state."""
        s = self._ask_session(sid)
        with self.lock:
            ask_dir = self._check_aid(s, aid)
            if self.ai_broken:
                raise SessionError(BROKEN_LABELS[self.ai_broken], 503, "ai_broken")
            st = askstore.AskStore(ask_dir)
            try:
                ans = st.get("answer")
                # an answer whose next step waits under its estimate (askwork) continues like a stopped one
                waits = isinstance(ans, dict) and bool(ans.get("estimate")) and bool(st.get("agent_pending"))
                if not st.get("stopped") and not waits:
                    raise SessionError("Only a question you stopped can be continued.", 409, "not_stopped")
                self._check_time_left(s, time.time())
                self._check_share(s.owner, s.client, time.time())
                busy = self._owner_busy(s.owner, except_aid=aid)
                if busy:
                    raise SessionError(_one_active(busy, s.id), 409, "busy")
                st.put("stopped", False)
                st.put("confirmed", True)      # Start reading after the estimate (askjob.confirm_step)
                st.release_held()
            finally:
                st.close()
            # A child still finishing its last batch must not stop after all.
            (ask_dir / "stop.flag").unlink(missing_ok=True)
            if s.ask_running == aid and aid in self._ai_running:
                self._ai_running[aid].resume = True   # its child already ended (or ends) partial: run it once more
                state = "queued"
            else:
                self._enqueue(s, aid)
                state = askstore.AskStore.read_state(ask_dir).get("state") or "queued"
        log.info("ask %s continued", _tag(aid))
        return state

    def delete_ask(self, sid: str, aid: str) -> None:
        s = self._ask_session(sid)
        with self.lock:
            ask_dir = self._check_aid(s, aid)
            self._drop_entry(aid)
            s.asks.pop(aid, None)
            proc = s.ask_proc if s.ask_running == aid else None
        if proc is not None:
            _stop_proc(proc, 5)
            with self.lock:
                if s.ask_running == aid:
                    s.ask_proc, s.ask_running, s.ask_started = None, None, 0.0
                    self._ai_running.pop(aid, None)
        chat = workspace.chat_of(ask_dir)       # read before the ask goes: its chat's results go with its last ask
        shutil.rmtree(ask_dir, ignore_errors=True)
        try:
            workspace.remove_chat_if_unused(s.dir, chat)
        except OSError:
            log.info("ask %s: chat workspace not removed", _tag(aid))
        try:
            # the ask's turns and steps go; with the chat's last ask, what memory knows only from that chat
            memory.ask_removed(s.dir, chat, aid)
        except (OSError, sqlite3.Error, memory.MemoryStoreError):
            log.info("ask %s: memory not cleaned", _tag(aid))
        log.info("ask %s deleted", _tag(aid))

    def ask_dir(self, sid: str, aid: str) -> Path:
        s = self._ask_session(sid)
        with self.lock:
            return self._check_aid(s, aid)

    def ask_active(self, sid: str, aid: str) -> bool:
        """Has this ask a child running, or is it queued or waiting for its index (work still to come)?"""
        s = self._ask_session(sid)
        with self.lock:
            self._check_aid(s, aid)
            info = s.asks.get(aid)
            return s.ask_running == aid or any(e.aid == aid for e in self.ai_queue) or \
                bool(info and info.waiting_index)

    def ask_state(self, sid: str, aid: str) -> dict:
        """state.json as the panel needs it: waiting labels reflect the queue and the pre-index right now."""
        s = self._ask_session(sid)
        with self.lock:
            ask_dir = self._check_aid(s, aid)
            ahead = self._ahead(aid)
        st = askstore.AskStore.read_state(ask_dir) or {"state": "queued", "label": queued_label(ahead)}
        if st.get("state") == "queued_index":
            st["label"] = index_label(indexdb.status(s.dir))
        elif st.get("state") == "queued" and st.get("why") != "yield":
            st["label"] = queued_label(ahead)
        st["ahead"] = ahead
        return st

    def list_asks(self, sid: str) -> list[dict]:
        s = self._ask_session(sid)
        with self.lock:
            items = sorted(s.asks.items(), key=lambda kv: kv[1].created, reverse=True)
        out = []
        for aid, info in items:
            st = askstore.AskStore.read_state(s.dir / "asks" / aid)
            state, label = st.get("state"), st.get("label")
            out.append({"id": aid, "request": info.request, "shown": info.shown, "kind": info.kind,
                        "state": state if isinstance(state, str) and state else "queued",
                        "label": label if isinstance(label, str) else "",
                        "created": info.created, "rows": _state_int(st.get("rows"))})
        return out

    def ai_status(self, aid: str | None = None) -> dict:
        with self.lock:
            return {"busy": bool(self._ai_running), "queued": len(self.ai_queue),
                    "running": len(self._ai_running), "ahead": self._ahead(aid) if aid else 0}

    # ------------------------------------------------------------------ Ask: helpers (callers hold self.lock)
    def _ask_session(self, sid: str) -> Session:
        if not sid or not _ID.match(sid):
            raise SessionError("Not found.", 404)
        with self.lock:
            s = self.sessions.get(sid)
        if s is None:
            raise SessionError("This file is no longer available. It may have been deleted automatically.", 404)
        return s

    @staticmethod
    def _check_aid(s: Session, aid: str) -> Path:
        if not aid or not ASK_ID.match(aid) or aid not in s.asks:
            raise SessionError(ASK_GONE, 404, "ask_gone")
        return s.dir / "asks" / aid

    @staticmethod
    def _hard_end(s: Session) -> float:
        return s.hard_end()

    def _deadline(self, s: Session) -> float:
        """An AI child must be finished by then (the hard expiry minus 2 minutes)."""
        return self._hard_end(s) - 120

    def _check_time_left(self, s: Session, now: float) -> None:
        if self._hard_end(s) - now < config.ASK_MIN_MINUTES * 60:
            raise SessionError(f"This file is deleted automatically {config.MAX_HOURS} hours after it was opened, "
                               "and too little time is left to answer a question. Open the file again to ask.",
                               409, "too_late")

    def _check_new_ask(self, s: Session, owner: str, kind: str, now: float) -> None:
        """The refusals of a new ask (spec 4.5.1). A directory needs no AI, so the AI checks do not apply to it."""
        if kind == "question" and self.ai_broken:
            raise SessionError(BROKEN_LABELS[self.ai_broken], 503, "ai_broken")
        self._check_time_left(s, now)
        if kind == "question":
            self._check_share(owner, s.client, now)
            busy = self._owner_busy(owner)
            if busy:
                raise SessionError(_one_active(busy, s.id), 409, "busy")
            if len(self.ai_queue) >= config.AI_QUEUE_MAX:
                raise SessionError(QUEUE_FULL, 429, "queue_full")
        if len(s.asks) >= config.ASK_MAX_ASKS_PER_SESSION:
            raise SessionError(f"This file already has {config.ASK_MAX_ASKS_PER_SESSION} questions. Delete one you "
                               "no longer need (under History), then ask again.", 409, "too_many")

    def _owner_busy(self, owner: str, except_aid: str | None = None) -> str | None:
        """Does this browser already have a question waiting, paused or being answered, on any file? The id of the
        session (file) it is in, else None."""
        queued = {e.aid for e in self.ai_queue}
        for s in self.sessions.values():
            if s.owner != owner:
                continue
            for aid, info in s.asks.items():
                if info.kind != "question" or aid == except_aid:
                    continue
                if info.waiting_index or aid in queued:
                    return s.id
                if s.ask_running == aid and not self._only_exiting(s, aid):
                    return s.id
        return None

    def _remove_if_gone(self, s: Session) -> None:
        """The session ended while its ask was being made, perhaps while its folder was being deleted: delete what
        is left of it (only ever a session folder of this run)."""
        if self.sessions.get(s.id) is None and self.run is not None and s.dir.parent == self.run.path:
            shutil.rmtree(s.dir, ignore_errors=True)

    def _check_still_open(self, s: Session) -> None:
        """The session was deleted (or expired) while its ask was being made: say so."""
        if self.sessions.get(s.id) is not s:
            raise SessionError("This file is no longer available. It may have been deleted automatically.", 404)

    # ---- each browser's and network address's share of the day's AI allowance (server mode)
    def _share_limits(self) -> tuple[ratelimit.Ledger, int | None, int] | None:
        """(ledger, tokens, requests) one browser or address may use in 24 hours; None when there is no limit."""
        if config.MODE != "server" or config.ASK_USER_SHARE >= 1.0:
            return None
        ledger = ratelimit.Ledger(self.ledger_path(), config.GROQ_MODEL)
        lim = ratelimit.Limiter(ledger, tpm=config.GROQ_TOKENS_PER_MINUTE, rpd=config.GROQ_REQUESTS_PER_DAY,
                                tpd=config.GROQ_TOKENS_PER_DAY, owner_set=config.GROQ_LIMITS_SET)
        share = config.ASK_USER_SHARE
        tokens = None if lim.tpd is None else max(1, int(share * lim.tpd))
        return ledger, tokens, max(1, int(share * lim.rpd))

    def share_reset_at(self, owner: str, client: str, now: float) -> float | None:
        """When this browser or address used up its share: the time it may use the AI again, else None."""
        try:
            limits = self._share_limits()
        except (OSError, ValueError) as exc:
            log.warning("ai share not checked (%s)", type(exc).__name__)
            return None
        if limits is None:
            return None
        ledger, cap_tokens, cap_requests = limits
        try:
            return self._share_reset(ledger, cap_tokens, cap_requests, owner, client, now)
        except (TypeError, ValueError, OverflowError) as exc:      # a ledger with numbers it cannot count
            log.warning("ai share not checked (%s)", type(exc).__name__)
            return None

    @staticmethod
    def _share_reset(ledger, cap_tokens, cap_requests, owner: str, client: str, now: float) -> float | None:
        reset = None
        for key in _user_keys(owner, client):
            buckets = ledger.used(key, now)
            requests, tokens = sum(int(b[1]) for b in buckets), sum(int(b[2]) for b in buckets)
            at = None
            for t, n, tok in buckets:
                if requests < cap_requests and (cap_tokens is None or tokens < cap_tokens):
                    break
                requests, tokens = requests - int(n), tokens - int(tok)
                at = float(t) + ratelimit.DAY + 1.0
            if at is not None and at > now:
                reset = at if reset is None else max(reset, at)
        return reset

    def share_left(self, owner: str, client: str, now: float) -> int | None:
        """The tokens this browser and address may still use today (the less of the two), None when no share
        limits them. A read on the free plan larger than this waits for Start (askjob.confirm_step)."""
        try:
            limits = self._share_limits()
            if limits is None or limits[1] is None:
                return None
            ledger, cap_tokens, _ = limits
            used = [sum(int(b[2]) for b in ledger.used(key, now)) for key in _user_keys(owner, client)]
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            log.warning("ai share not read (%s)", type(exc).__name__)
            return None
        return max(0, int(cap_tokens) - max(used, default=0))

    def _check_share(self, owner: str, client: str, now: float) -> None:
        reset = self.share_reset_at(owner, client, now)
        if reset is not None:
            raise SessionError(share_message(reset, now), 429, "share_used", {"resume_at": round(reset)})

    def _charge_ai(self, now: float) -> None:
        """Counts what each running ask's child spent since the last look against its browser's and network
        address's share. Several children may run at once: each counts its own requests in the ledger under its
        ask (ratelimit.holder_key), so one browser is never charged for another's. Growth no child claimed (a
        child of an older version) is charged as before only when one child runs, whose it then is. Under
        self.lock."""
        try:
            ledger = ratelimit.Ledger(self.ledger_path(), config.GROQ_MODEL)
            spent = ledger.spent()
            seen, self._spent_seen = self._spent_seen, spent
            claimed = [0, 0]
            charges: list[tuple[AiEntry, int, int]] = []
            for e in list(self._ai_running.values()):
                mine = ledger.spent_by(ratelimit.holder_key(e.aid))
                before, e.spent_seen = e.spent_seen, mine
                if before is None:
                    continue
                requests, tokens = mine[0] - before[0], mine[1] - before[1]
                claimed[0] += max(0, requests)
                claimed[1] += max(0, tokens)
                charges.append((e, requests, tokens))
            if seen is not None and len(self._ai_running) == 1:
                (e,) = self._ai_running.values()
                rest = (spent[0] - seen[0] - claimed[0], spent[1] - seen[1] - claimed[1])
                if rest[0] > 0 or rest[1] > 0:
                    charges.append((e, max(0, rest[0]), max(0, rest[1])))
            if config.MODE != "server":
                return
            for e, requests, tokens in charges:
                if requests <= 0 and tokens <= 0:
                    continue
                s = self.sessions.get(e.sid)
                ledger.charge(_user_keys(e.owner, s.client if s is not None else ""), requests=requests,
                              tokens=tokens, t=now)
        except (OSError, ValueError, SessionError) as exc:
            log.warning("ai share not counted (%s)", type(exc).__name__)

    def _share_pause(self, s: Session, e: AiEntry, now: float) -> bool:
        """A queued ask whose browser or address used up its share waits until the share is free again (shown
        as paused). True when it was held back."""
        reset = self.share_reset_at(e.owner, s.client, now)
        if reset is None:
            return False
        ask_dir = s.dir / "asks" / e.aid
        if askjob.settle_list(ask_dir, share_message(reset, now)):
            # a list made without the AI stays shown as it is: its typed change is closed with the reason
            self._drop_entry(e.aid)
            return True
        e.not_before = reset
        self._set_state(ask_dir, "paused", SHARE_LABEL, resume_at=reset, why="share")
        log.info("ask %s waits for its share of the allowance", _tag(e.aid))
        return True

    def _only_exiting(self, s: Session, aid: str) -> bool:
        """Its child already wrote a final state and will not be run again (it is collected on the next tick)."""
        ask_dir = s.dir / "asks" / aid
        if askstore.AskStore.read_state(ask_dir).get("state") not in FINAL_STATES:
            return False
        e = self._ai_running.get(aid)
        if e is None or (ask_dir / "stop.flag").exists():     # a late Stop: no rerun (_ask_finished)
            return True
        return not (e.resume or (e.rerun and self._pending(ask_dir) > 0))

    @staticmethod
    def _create_store(ask_dir: Path, request: str, kind: str, now: float, tz_min: int = 0, shown: str = "",
                      depth: str = "moderate", earlier: str | None = None, plan: askstore.Plan | None = None,
                      ask_first: bool = False, rules: list[str] | None = None) -> None:
        st = askstore.AskStore(ask_dir, create=True)
        try:
            st.put("request", request)
            if ask_first:
                st.put("ask_first", True)
            if rules:
                st.put(askrules.KEY, rules)
            if plan is not None:
                st.save_plan(plan)
            if earlier and re.fullmatch(r"[A-Za-z0-9_-]{6,40}", earlier):
                st.put("earlier_ask", earlier)
            # the chat it belongs to (the first ask of its chain), kept so the chat's workspace of saved results
            # stays the same one even when the asks before it are deleted (workspace.chat_of)
            st.put("chat", workspace.chat_for_new(ask_dir.parent, ask_dir.name, earlier))
            if depth == "deep":
                st.put("depth", "deep")
            if shown:
                st.put("shown", shown)
            st.put("kind", kind)
            st.put("created", now)
            if tz_min:
                st.put("tz_min", textutil.tz_minutes(tz_min))
            if not st.versions():
                st.add_version(0, "First answer", [], "start")
        finally:
            st.close()

    def _index_ready(self, s: Session) -> bool:
        if s.preindex is not None and not s.preindex.is_alive():
            self._index_finished(s)        # it ended since the last tick: collect it now rather than make asks wait
        if not s.index_ready and s.preindex is None and indexdb.ready(s.dir):
            s.index_ready = True
        return s.index_ready

    def _wait_index(self, s: Session, aid: str) -> str:
        """Park an ask until the pre-index is ready; fail it at once when the pre-index failed for good."""
        ask_dir = s.dir / "asks" / aid
        if s.index_attempts >= 2:
            self._fail(ask_dir, "index", index_failed_label(indexdb.status(s.dir).get("error") or "internal"))
            return "failed"
        s.asks[aid].waiting_index = True
        self._set_state(ask_dir, "queued_index", index_label(indexdb.status(s.dir)))
        return "queued_index"

    def _enqueue(self, s: Session, aid: str, not_before: float = 0.0, *, write: bool = True) -> None:
        """Queue an ask for the AI child (at the back), once. write=False keeps the state its child left
        (paused or taking turns)."""
        info = s.asks.get(aid)
        if info is None:
            return
        ask_dir = s.dir / "asks" / aid
        if self.ai_broken:
            if not askjob.settle_list(ask_dir, BROKEN_LABELS[self.ai_broken]):
                self._fail(ask_dir, self.ai_broken, BROKEN_LABELS[self.ai_broken])
            return
        if s.ask_running == aid:
            # Its child is running: it picks new tasks up as it goes, and runs once more if it ends first.
            if aid in self._ai_running:
                self._ai_running[aid].rerun = True
            return
        if any(e.aid == aid for e in self.ai_queue):
            return
        if not self._index_ready(s):
            if not info.waiting_index:
                self._wait_index(s, aid)
            return
        self.ai_queue.append(AiEntry(sid=s.id, aid=aid, owner=s.owner, not_before=not_before))
        if write:
            ahead = self._ahead(aid)
            label = queued_label(ahead)
            self._set_state(ask_dir, "queued", label, kind="queued", ahead=ahead)

    @staticmethod
    def _is_list(s: Session, aid: str) -> bool:
        """A list of people or emails made without the AI (built at once, or built and then changed by it)."""
        info = s.asks.get(aid)
        if info is not None and info.kind in askstore.STATIC_KINDS:
            return True
        try:
            st = askstore.AskStore(s.dir / "asks" / aid)
        except (OSError, sqlite3.Error):
            return False
        try:
            return askjob.built_list(st)
        except sqlite3.Error:
            return False
        finally:
            st.close()

    def _drop_entry(self, aid: str) -> None:
        self.ai_queue[:] = [e for e in self.ai_queue if e.aid != aid]

    def _ahead(self, aid: str | None) -> int:
        """How many questions must end (or take turns) before this one starts: those running and those queued
        before it that could start now (a paused question waiting for its time does not hold anyone up), less
        the AI children that may run at once."""
        if not aid or aid in self._ai_running:
            return 0
        now = time.time()
        n = 0
        for e in self.ai_queue:
            if e.aid == aid:
                return max(0, len(self._ai_running) + n - self._ai_slots() + 1)
            if e.not_before <= now:
                n += 1
        return 0

    def _ai_slots(self) -> int:
        """AI children allowed at once: config.AI_CHILDREN on a paid plan. On the free plan the key's tokens a
        minute set the pace however many run, so config.AI_CHILDREN_FREE (1 unless set): questions then wait in
        the queue and each is answered as soon as it can be, rather than all of them slowly together."""
        most = max(1, int(config.AI_CHILDREN))
        free = max(1, min(most, int(config.AI_CHILDREN_FREE)))
        if free >= most:
            return most
        try:
            return most if self._paid_plan() else free
        except Exception as exc:          # a ledger that cannot be read: the safe number
            log.info("ai plan not read (%s)", type(exc).__name__)
            return free

    def _paid_plan(self) -> bool:
        """Groq's stated limits (kept in the ledger by the children) or the owner's settings say a paid plan."""
        ledger = ratelimit.Ledger(self.ledger_path(), config.GROQ_MODEL)
        return ratelimit.Limiter(ledger, tpm=config.GROQ_TOKENS_PER_MINUTE, rpd=config.GROQ_REQUESTS_PER_DAY,
                                 tpd=config.GROQ_TOKENS_PER_DAY, owner_set=config.GROQ_LIMITS_SET).paid

    def _owner_running(self, owner: str) -> bool:
        return any(e.owner == owner for e in self._ai_running.values())

    @staticmethod
    def _hold(ask_dir: Path) -> None:
        """Stop by the user: no more reading until Continue (new refine tasks still run)."""
        st = askstore.AskStore(ask_dir)
        try:
            st.put("stopped", True)
            st.hold_pending(("extract",))
        finally:
            st.close()

    @staticmethod
    def _set_state(ask_dir: Path, state: str, label: str, *, kind: str = "state", error: str | None = None,
                   resume_at: float | None = None, why: str | None = None, ahead: int | None = None) -> None:
        """Write state.json and log one event for an ask the Manager holds. Never raises."""
        try:
            askstore.AskStore.write_state(ask_dir, state=state, label=label, why=why, error=error, note=None,
                                          resume_at=resume_at)
            st = askstore.AskStore(ask_dir)
            try:
                if kind == "queued":
                    st.event("queued", ahead=ahead or 0, label=label)
                elif kind == "partial":
                    st.event("partial", label=label)
                elif kind == "error":
                    st.event("error", code=error, label=label)
                else:
                    st.event("state", state=state, label=label)
            finally:
                st.close()
        except (OSError, sqlite3.Error, ValueError) as exc:
            log.warning("ask %s state not written (%s)", _tag(ask_dir.name), type(exc).__name__)

    def _fail(self, ask_dir: Path, code: str, label: str) -> None:
        self._set_state(ask_dir, "failed", label, kind="error", error=code)
        log.info("ask %s failed (%s)", _tag(ask_dir.name), code)

    def _pending(self, ask_dir: Path) -> int:
        try:
            st = askstore.AskStore(ask_dir)
        except (OSError, sqlite3.Error):
            return 0
        try:
            return st.pending_count(RERUN_TASKS)
        finally:
            st.close()

    def ledger_path(self) -> Path:
        return (self.app_dir or self.root.parent) / "ai-ledger.json"

    # ------------------------------------------------------------------ Ask: the scheduler's part (under self.lock)
    def _reader_slots(self) -> int:
        """Files read at once: the job slots a pre-index being built does not hold, and always at least one. A
        pre-index is never stopped to make room for reading a file (all it had done would be lost and built again
        from scratch): a file that finds the slots full waits its turn in the queue instead."""
        building = sum(1 for s in self.sessions.values() if s.preindex is not None and not s.index_stopping)
        return max(1, config.MAX_PARALLEL_JOBS - building)

    def _start_preindex(self, now: float) -> None:
        if not config.ask_enabled():
            return
        if any(sid in self.sessions and self.sessions[sid].state == "queued" for sid in self.queue):
            return      # never ahead of a file waiting to be read
        building = sum(1 for s in self.sessions.values() if s.preindex is not None)
        # a mailbox with a question waiting goes first, then the oldest
        for s in sorted(self.sessions.values(),
                        key=lambda x: (not any(a.waiting_index for a in x.asks.values()), x.created)):
            if building >= config.PREINDEX_PARALLEL or self._running() + building >= config.MAX_PARALLEL_JOBS:
                return
            if not s.index_wanted or s.state != "ready" or s.preindex is not None or self._index_ready(s):
                continue
            # An index built by another version of the program reads "missing" here, so it is built again.
            state = indexdb.build_status(s.dir).get("state")
            # Two tries at most, whatever the status says: a child that died before writing it leaves "missing".
            if state in ("missing", "failed") and s.index_attempts < 2:
                if self._launch_preindex(s, now):
                    building += 1

    def _launch_preindex(self, s: Session, now: float) -> bool:
        self._stop_ahead(s)             # what it has read is used; the rest is read here
        idx = indexdb.index_dir(s.dir)
        for stale in ("index.db.part", "preindex.json"):
            try:
                (idx / stale).unlink(missing_ok=True)
            except OSError:
                pass
        try:
            p = self.preindex_launcher(s.dir, _preindex_opts(), _debug())
            p.start()
        except Exception as exc:
            log.warning("session %s pre-index could not start (%s)", s.id[:6], type(exc).__name__)
            idx.mkdir(mode=0o700, exist_ok=True)
            write_json(idx / "status.json", {"state": "failed", "error": "internal", "finished": now}, attempts=10)
            self._index_failed(s)
            return False
        s.preindex, s.index_started, s.index_reset = p, now, False
        s.index_sig, s.index_progress_at, s.index_stopping, s.index_why = None, now, 0.0, ""
        log.info("session %s pre-index started", s.id[:6])
        return True

    def _watch_preindex(self, s: Session, now: float) -> None:
        """Stop a pre-index that takes far too long or stops making progress: it holds a job slot and its
        questions wait for it. Its end is then collected as a failed try (_index_finished)."""
        p = s.preindex
        if s.index_stopping:
            if now - s.index_stopping > PREINDEX_KILL_AFTER_S:
                p.kill()            # it ignored the polite stop (a stuck document reader, for example)
            return
        why = ""
        if now - s.index_started > config.job_seconds(s.length):
            why = "time limit"
        elif config.STALL_MINUTES > 0:
            st = indexdb.status(s.dir)
            sig = (st.get("stage"), st.get("done"), st.get("total"))
            if sig != s.index_sig:
                s.index_sig, s.index_progress_at = sig, now
            elif now - s.index_progress_at > config.STALL_MINUTES * 60:
                why = "no progress"
        if why:
            s.index_stopping, s.index_why = now, why
            log.info("session %s pre-index stopped (%s)", s.id[:6], why)
            p.terminate()

    def _index_finished(self, s: Session) -> None:
        p = s.preindex
        p.join(0)
        code = p.exitcode
        s.preindex = None
        why, s.index_why, s.index_stopping = s.index_why, "", 0.0
        if code is not None and code < 0:
            self._kill_docworkers(s)        # killed by a signal: its own cleanup did not run
        if s.index_reset:
            s.index_reset = False
            self._forget_index(s)
            return
        if indexdb.ready(s.dir):
            s.index_ready = True
            docsahead.forget(s.dir)
            log.info("session %s pre-index ready", s.id[:6])
            self._release_waiters(s)
            return
        status = indexdb.status(s.dir)
        if status.get("state") != "failed" or why:   # it ended without saying why, or the watch stopped it
            try:
                indexdb.index_dir(s.dir).mkdir(mode=0o700, exist_ok=True)   # it may have died before creating it
            except OSError:
                pass        # the session folder is gone; the attempts count still stops further tries
            write_json(indexdb.index_dir(s.dir) / "status.json",
                       {**status, "state": "failed", "error": why or "internal", "finished": time.time()},
                       attempts=10)
        self._index_failed(s)

    def _index_failed(self, s: Session) -> None:
        s.index_attempts += 1
        code = indexdb.status(s.dir).get("error") or "internal"
        log.info("session %s pre-index failed (%s), attempt %d", s.id[:6], code, s.index_attempts)
        if s.index_attempts < 2:
            return          # tried again on a later tick
        label = index_failed_label(code)
        for aid, info in s.asks.items():
            if info.waiting_index:
                info.waiting_index = False
                self._fail(s.dir / "asks" / aid, "index", label)

    @staticmethod
    def _forget_index(s: Session) -> None:
        """Back to "missing" (index_wanted stays), so the pre-index starts again from scratch later."""
        idx = indexdb.index_dir(s.dir)
        for name in ("status.json", "index.db.part", "preindex.json"):
            try:
                (idx / name).unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _kill_docworkers(s: Session) -> None:
        """Stop the document readers of a pre-index child that was killed before it could stop them. The file
        only ever lists live process groups, so no unrelated process is signalled."""
        if not hasattr(os, "killpg"):
            return
        own = os.getpgrp()
        for pg in read_json(indexdb.index_dir(s.dir) / "preindex.json").get("pgids") or []:
            try:
                pg = int(pg)
                if pg > 1 and pg != own:
                    os.killpg(pg, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, ValueError, TypeError, OSError):
                pass
        shutil.rmtree(indexdb.index_dir(s.dir) / "reading", ignore_errors=True)     # their folders, with the file being read

    def _release_ready_indexes(self) -> None:
        """Asks waiting for an index that became ready without a child of ours (it was built earlier)."""
        for s in self.sessions.values():
            if s.preindex is None and any(i.waiting_index for i in s.asks.values()) and self._index_ready(s):
                self._release_waiters(s)

    def _release_waiters(self, s: Session) -> None:
        for aid, info in list(s.asks.items()):
            if not info.waiting_index:
                continue
            info.waiting_index = False
            if info.kind in askstore.STATIC_KINDS:
                self._set_state(s.dir / "asks" / aid, "searching", _STATIC_LABELS[info.kind])
                threading.Thread(target=self.build_static, args=(s.id, aid), kwargs={"wait": True},
                                 name="pstv-static",
                                 daemon=True).start()
            else:
                self._enqueue(s, aid)

    def _ask_finished(self, s: Session) -> None:
        """The AI child ended: decide what happens to its ask (spec 4.5.1 d, first matching row)."""
        p = s.ask_proc
        p.join(0)
        code = p.exitcode
        self._charge_ai(time.time())  # its last requests, before the entry is let go
        pid = getattr(p, "pid", None)
        if code not in (askjob.EXIT_DONE, askjob.EXIT_PAUSED, askjob.EXIT_DEADLINE, EXIT_YIELD) and \
                isinstance(pid, int) and pid != os.getpid():
            try:            # killed or crashed: the places it held in the shared minute window are let go
                ratelimit.Ledger(self.ledger_path(), config.GROQ_MODEL).forget_process(pid)
            except (OSError, ValueError) as exc:
                log.info("ask child's minute window not cleared (%s)", type(exc).__name__)
        aid = s.ask_running
        entry = self._ai_running.pop(aid, None) if aid is not None else None
        s.ask_proc, s.ask_running, s.ask_started = None, None, 0.0
        if aid is None or aid not in s.asks:
            return
        ask_dir = s.dir / "asks" / aid
        st = askstore.AskStore.read_state(ask_dir)
        state, error = st.get("state"), st.get("error")
        log.info("ask %s round ended (exit %s, %s)", _tag(aid), code, state)
        stop_late = self._late_flags(ask_dir)
        if error in BROKEN_LABELS and state in FINAL_STATES:
            # failed, or a list that stays done while the AI refused a change to it (askjob.list_changes)
            self._switch_off(error)
        elif stop_late and state in FINAL_STATES:
            pass            # the user's Stop came after the last check: the ask ended anyway; no rerun
        elif stop_late and state in ("paused", "queued") and askjob.settle_list(ask_dir, WHY_STOPPED):
            pass            # a list waiting to be narrowed: kept whole, and it says it was not narrowed
        elif stop_late and state in ("paused", "queued"):
            self._hold(ask_dir)          # Stop pressed during its last batch: it waits for Continue, not the queue
            self._set_state(ask_dir, "partial", partial_label(st, WHY_STOPPED), kind="partial")
        elif state == "paused":
            resume_at = float(st.get("resume_at") or 0) or time.time() + 60
            self._enqueue(s, aid, resume_at, write=False)
        elif code == EXIT_YIELD and state == "queued":
            self._enqueue(s, aid, 0.0, write=False)
        elif state in FINAL_STATES:
            if entry is not None and (entry.resume or (entry.rerun and self._pending(ask_dir) > 0)):
                self._enqueue(s, aid, write=not self._is_list(s, aid))
        elif entry is not None and entry.turned_out and s.asks[aid].turned_out < MAX_TURNED_OUT:
            s.asks[aid].turned_out += 1             # no fault of the question: it goes on when its turn comes again
            self._set_state(ask_dir, "queued", askjob.LABEL_YIELD, kind="queued", ahead=self._ahead(aid))
            self._enqueue(s, aid, 0.0, write=False)
        elif not askjob.settle_list(ask_dir, askjob.NOW_INTERNAL):
            self._fail(ask_dir, "internal", LABEL_INTERNAL)

    @staticmethod
    def _late_flags(ask_dir: Path) -> bool:
        """Remove the flags a child ended without seeing, so they cannot cut short its next round. True when one
        of them was a Stop."""
        stop = False
        for name in ("stop.flag", "yield.flag"):
            try:
                (ask_dir / name).unlink()
                stop = stop or name == "stop.flag"
            except FileNotFoundError:
                pass
            except OSError:
                stop = stop or name == "stop.flag"
        return stop

    def _switch_off(self, code: str) -> None:
        """The AI service refused this server (key or certificate): no question can be answered until a restart."""
        self.ai_broken = code
        label = BROKEN_LABELS[code]
        log.warning("Ask is switched off until the server restarts (%s)", code)
        for e in self.ai_queue:
            s = self.sessions.get(e.sid)
            if s is not None and e.aid in s.asks and not askjob.settle_list(s.dir / "asks" / e.aid, label):
                self._fail(s.dir / "asks" / e.aid, code, label)
        self.ai_queue.clear()
        for s in self.sessions.values():
            for aid, info in s.asks.items():
                if info.waiting_index and info.kind == "question":
                    info.waiting_index = False
                    self._fail(s.dir / "asks" / aid, code, label)

    def _could_start(self, e: AiEntry, now: float) -> bool:
        s = self.sessions.get(e.sid)
        return (s is not None and e.aid in s.asks and s.state == "ready" and self._index_ready(s)
                and e.not_before <= now)

    def _start_ask(self, now: float) -> None:
        """Start queued asks, in queue order, while AI children may run (_ai_slots). One child per browser: a
        browser's questions are answered one after another, never side by side."""
        if self.ai_broken or not self.ai_queue or not config.ask_enabled():
            return
        slots = None
        for e in list(self.ai_queue):
            if slots is None:
                slots = self._ai_slots()
            if len(self._ai_running) >= slots:
                return
            s = self.sessions.get(e.sid)
            if s is None or e.aid not in s.asks:
                self.ai_queue.remove(e)
                continue
            if e.aid in self._ai_running or s.ask_proc is not None or self._owner_running(e.owner):
                continue
            if not self._could_start(e, now):
                continue
            if self._share_pause(s, e, now):
                continue
            self.ai_queue.remove(e)
            ask_dir = s.dir / "asks" / e.aid
            deadline = self._deadline(s)
            if now >= deadline - 60:
                if not askjob.settle_list(ask_dir, WHY_ENDING):
                    current = askstore.AskStore.read_state(ask_dir)
                    self._set_state(ask_dir, "partial", partial_label(current, WHY_ENDING), kind="partial")
                continue
            self._launch_ask(s, e, deadline, now)

    def _launch_ask(self, s: Session, e: AiEntry, deadline: float, now: float) -> bool:
        ask_dir = s.dir / "asks" / e.aid
        ai = llm.provider_settings()
        if ai is None:
            if not askjob.settle_list(ask_dir, askjob.NOW_INTERNAL):
                self._fail(ask_dir, "internal", LABEL_INTERNAL)
            return False
        self._charge_ai(now)          # the baseline: what the ledger counts from now on is this ask's
        try:
            # what this browser may still spend today: a free-plan read larger than it shows its cost first
            st = askstore.AskStore(ask_dir)
            try:
                st.put("share_left", self.share_left(e.owner, s.client, now))
            finally:
                st.close()
        except Exception as exc:          # a guard only: the ask runs without it
            log.info("ask %s share not noted (%s)", _tag(e.aid), type(exc).__name__)
        try:
            # what the ledger counts for this ask from now on is charged to its browser (_charge_ai)
            e.spent_seen = ratelimit.Ledger(self.ledger_path(), config.GROQ_MODEL).spent_by(
                ratelimit.holder_key(e.aid))
        except (OSError, ValueError) as exc:
            e.spent_seen = None
            log.info("ask %s spending not noted (%s)", _tag(e.aid), type(exc).__name__)
        try:
            p = self.ask_launcher(AskLaunch(ask_dir=ask_dir, session_dir=s.dir, ledger=self.ledger_path(),
                                            deadline=deadline, ai=ai, debug=_debug()))
            p.start()
        except Exception as exc:
            log.warning("ask %s could not start (%s)", _tag(e.aid), type(exc).__name__)
            if not askjob.settle_list(ask_dir, askjob.NOW_INTERNAL):
                self._fail(ask_dir, "internal", LABEL_INTERNAL)
            return False
        e.rerun = e.yielded = e.resume = False
        e.yielded_at = 0.0
        s.ask_proc, s.ask_running, s.ask_started = p, e.aid, now
        self._ai_running[e.aid] = e
        log.info("ask %s round started (%d running)", _tag(e.aid), len(self._ai_running))
        return True

    def _take_turns(self, now: float) -> None:
        """When every AI child is busy and a question waits, the child that has run longest past a full slice
        yields to it (it continues later), one at a time. A child asked to yield that is still running
        YIELD_GRACE_S later is stuck inside one step (no batch ends): it is stopped, so one question never holds
        the AI for everyone."""
        running = list(self._ai_running.values())
        yielding = False
        for e in running:
            if not e.yielded:
                continue
            yielding = True
            s = self.sessions.get(e.sid)
            p = s.ask_proc if s is not None else None
            if p is not None and e.yielded_at and now - e.yielded_at > YIELD_GRACE_S and p.is_alive():
                log.warning("ask %s did not stop when asked: stopped", _tag(e.aid))
                e.yielded_at, e.turned_out = 0.0, True
                p.terminate()
                p.join(3)
                if p.is_alive():
                    p.kill()
                    p.join(2)
        if yielding or not running:
            return
        over = []
        for e in running:
            s = self.sessions.get(e.sid)
            if s is not None and s.ask_proc is not None and now - s.ask_started >= config.AI_SLICE_SECONDS:
                over.append((s.ask_started, e, s))
        if not over:
            return
        if not any(x.aid not in self._ai_running and not self._owner_running(x.owner) and self._could_start(x, now)
                   for x in self.ai_queue):
            return
        if len(running) < self._ai_slots():
            return          # a child may still start: the waiting question starts without anyone yielding
        _, e, s = min(over, key=lambda o: o[0])
        try:
            (s.dir / "asks" / e.aid / "yield.flag").touch()
            e.yielded, e.yielded_at = True, now
            log.info("ask %s asked to take turns", _tag(e.aid))
        except OSError:
            pass

    # ------------------------------------------------------------------ expiry
    def _janitor(self) -> None:
        while not self._stop.wait(20):
            try:
                self._awake()
                self._sweep()
            except Exception:
                log.exception("janitor error")

    def _sweep(self) -> None:
        now = time.time()
        with self.lock:
            expired = [s for s in self.sessions.values() if now > s.expires_at()]
            finished = [s for s in self.sessions.values() if s.state in ("ready", "failed") and s.proc is None]
        for s in expired:
            self.delete(s, "expired")
        for s in finished:
            s.drop_copy()
        # remove any folder in this copy's own run folder that no longer belongs to a session
        run = self.run
        if run is None or run.closed or not (run.path / workfolder.RUN_MARKER).is_file():
            return
        with self.lock:
            known = set(self.sessions)
        try:
            for child in run.path.iterdir():
                if (child.is_dir() and not child.is_symlink() and _ID.match(child.name)
                        and child.name not in known and now - child.stat().st_mtime > 120):
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass


def _title(filename: str) -> str:
    base = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return base.rsplit(".", 1)[0] if "." in base else base


manager = Manager()
