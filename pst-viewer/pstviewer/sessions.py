"""Temporary viewing sessions: one per open file, deleted automatically."""

from __future__ import annotations

import json
import logging
import os
import multiprocessing
import re
import secrets
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import config, workfolder
from .worker import DISK_FULL, export_main, ingest_main, read_json, write_json

log = logging.getLogger("pstviewer.sessions")
_ID = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_ctx = multiprocessing.get_context("spawn")

# One message for every reason a typed or chosen location cannot be opened, so the answer never tells
# whether a file exists somewhere it should not be read from.
NOT_OPENABLE = ("That file could not be opened. Check that the location is right, that Outlook is closed, "
                "and that you are allowed to read the file.")
NOT_PST = "This is not an Outlook data file (.pst or .ost)."
WRONG_TYPE = "Please choose an Outlook data file ending in .pst or .ost."
DRAINING = ("The viewer is about to be restarted for maintenance, so it is not taking new files right now. "
            "Please try again in a few minutes.")


SIZE_STEP = 256 * 1024 * 1024   # website space checks round file sizes up to this step


class SessionError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code


class _NotOpenable(Exception):
    pass


def size_text(n: float) -> str:
    return f"{n / config.GB:.1f} GB" if n >= config.GB else f"{max(1, round(n / config.MB))} MB"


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
        return config.SPACE_FACTOR - 1 if self.in_place else config.SPACE_FACTOR

    @property
    def db_path(self) -> Path:
        return self.dir / "mail.db"

    def expires_at(self) -> float:
        hard = self.created + config.MAX_HOURS * 3600
        if self.state == "uploading":
            # an upload that stops sending data is removed, whatever else the browser does
            return min(self.last_progress + config.UPLOAD_STALL_MINUTES * 60, hard)
        if self.state in ("queued", "processing"):
            return hard
        return min(self.last_seen + config.IDLE_MINUTES * 60, hard)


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

    # ------------------------------------------------------------------ capacity
    def free_bytes(self) -> int:
        try:
            where = self.run.path if self.run is not None and not self.run.closed else config.WORK_DIR
            return shutil.disk_usage(where).free
        except OSError:
            return 0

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

    def create(self, owner: str, filename: str, length: int, client: str = "") -> Session:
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
            ok, why, status, code = self.capacity_for(length, config.SPACE_FACTOR - 1)
            if not ok:
                raise SessionError(why, status, code)
            sid = secrets.token_urlsafe(24)
            d = self.root / sid
            d.mkdir(mode=0o700)
            (d / "exports").mkdir(mode=0o700)
            s = Session(id=sid, owner=owner, filename=p.name[:255], length=length, dir=d, original=p, client=client)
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
            if s.state == "uploading":
                s.state = "queued"
                self.queue.append(s.id)
                log.info("session %s upload complete, queued", s.id[:6])

    def fail(self, s: Session, message: str) -> None:
        with self.lock:
            self._failed(s, message, "rejected")

    def _failed(self, s: Session, message: str, why: str) -> None:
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
        procs = [s.proc] + [e.get("proc") for e in s.exports.values()]
        for p in procs:
            if p is not None and p.is_alive():
                p.terminate()
                p.join(wait)
                if p.is_alive():
                    p.kill()
                    p.join(1)

    # ------------------------------------------------------------------ jobs
    def _running(self) -> int:
        return sum(1 for s in self.sessions.values() if s.state == "processing")

    def _scheduler(self) -> None:
        while not self._stop.wait(0.5):
            try:
                self._tick()
            except Exception:
                log.exception("scheduler error")

    def _exit_message(self, code: int | None) -> str:
        if self.free_bytes() < config.DISK_RESERVE_GB * config.GB:
            return DISK_FULL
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
            s.state = "ready"
            s.finished = time.time()
            s.last_seen = max(s.last_seen, s.finished)   # give the person time to come back to it
            s.drop_copy()   # if Windows still held it when the reader tried
            log.info("session %s ready items=%s", s.id[:6], (st.get("stats") or {}).get("items"))
        else:
            self._failed(s, st.get("message") or self._exit_message(code), f"reader exit code {code}")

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
        limit = config.job_seconds(s.length)
        if now - (s.started or now) > limit:
            self._stop_job(s, f"Reading this file took longer than {limit // 60} minutes, so it was stopped. "
                              "The file may be damaged, or too large for this server.", "time limit")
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

    def _tick(self) -> None:
        now = time.time()
        watch = now - self._last_watch >= 5
        if watch:
            self._last_watch = now
        with self.lock:
            for s in list(self.sessions.values()):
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
            while self.queue and self._running() < config.MAX_PARALLEL_JOBS:
                sid = self.queue.popleft()
                s = self.sessions.get(sid)
                if s is None or s.state != "queued":
                    continue
                s.state = "processing"
                s.started = s.progress_at = time.time()
                s.progress_sig = None
                p = _ctx.Process(target=ingest_main,
                                 args=(str(s.dir), config.WORKER_MEMORY_GB, str(s.original) if s.in_place else None),
                                 name=f"pstv-read-{sid[:6]}", daemon=True)
                p.start()
                s.proc = p
                log.info("session %s reading started", sid[:6])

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
                raise SessionError("There is not enough free space on the server to prepare this download.", 507)
            eid = secrets.token_urlsafe(12)
            p = _ctx.Process(target=export_main,
                             args=(str(s.dir), eid, fmt, params, _title(s.filename), config.WORKER_MEMORY_GB),
                             name=f"pstv-export-{eid[:6]}", daemon=True)
            s.exports[eid] = {"proc": p, "format": fmt, "created": time.time()}
            p.start()
            log.info("session %s export started format=%s", s.id[:6], fmt)
            return eid

    # ------------------------------------------------------------------ expiry
    def _janitor(self) -> None:
        while not self._stop.wait(20):
            try:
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
