"""Temporary viewing sessions: one per uploaded file, deleted automatically."""

from __future__ import annotations

import json
import logging
import multiprocessing
import re
import secrets
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .worker import export_main, ingest_main, read_json

log = logging.getLogger("pstviewer.sessions")
_ID = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_ctx = multiprocessing.get_context("spawn")


class SessionError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Session:
    id: str
    owner: str
    filename: str
    length: int
    dir: Path
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    offset: int = 0
    state: str = "uploading"          # uploading -> queued -> processing -> ready | failed
    message: str = ""
    proc: object = None
    started: float | None = None
    finished: float | None = None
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
        """Delete the uploaded copy (never an original opened in place)."""
        if self.original is None:
            (self.dir / "source.pst").unlink(missing_ok=True)

    @property
    def space_factor(self) -> float:
        return config.SPACE_FACTOR - 1 if self.in_place else config.SPACE_FACTOR

    @property
    def db_path(self) -> Path:
        return self.dir / "mail.db"

    def expires_at(self) -> float:
        return min(self.last_seen + config.IDLE_MINUTES * 60, self.created + config.MAX_HOURS * 3600)


class Manager:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.queue: deque[str] = deque()
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.wipe()
        for target, name in ((self._scheduler, "pstv-scheduler"), (self._janitor, "pstv-janitor")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        with self.lock:
            for s in list(self.sessions.values()):
                self._kill(s)
        self.wipe()

    def wipe(self) -> None:
        """Remove every temporary file. Called at start and stop: nothing survives a restart."""
        root = config.WORK_DIR
        root.mkdir(parents=True, exist_ok=True)
        for child in root.iterdir():
            if child.is_dir() and _ID.match(child.name):
                shutil.rmtree(child, ignore_errors=True)
            elif child.is_file() and child.suffix in (".tmp", ".part"):
                child.unlink(missing_ok=True)

    # ------------------------------------------------------------------ capacity
    def free_bytes(self) -> int:
        config.WORK_DIR.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(config.WORK_DIR).free

    def _reserved(self) -> int:
        """Space still needed by files that are uploading or being read."""
        total = 0
        for s in self.sessions.values():
            if s.state in ("uploading", "queued", "processing"):
                used = 0 if s.in_place else s.offset
                total += max(0, int(s.length * s.space_factor) - used)
        return total

    def available_bytes(self) -> int:
        return self.free_bytes() - self._reserved() - int(config.DISK_RESERVE_GB * config.GB)

    def capacity_for(self, length: int, factor: float | None = None) -> tuple[bool, str]:
        limit = config.max_file_bytes()
        if limit and length > limit:
            return False, f"This file is larger than the {config.MAX_FILE_GB:g} GB limit set for this portal."
        need = int(length * (config.SPACE_FACTOR if factor is None else factor))
        available = self.available_bytes()
        if need > available:
            return False, ("There is not enough free space on the server for this file right now "
                           f"(needs about {need / config.GB:.1f} GB, available {max(0, available) / config.GB:.1f} GB). "
                           "Please try again later or ask IT.")
        return True, ""

    # ------------------------------------------------------------------ sessions
    def create(self, owner: str, filename: str, length: int) -> Session:
        if length <= 0:
            raise SessionError("The file is empty.")
        with self.lock:
            mine = [s for s in self.sessions.values() if s.owner == owner]
            if len(mine) >= config.MAX_SESSIONS_PER_BROWSER:
                raise SessionError("You already have the maximum number of files open. "
                                   "Delete one you no longer need, then try again.", 429)
            ok, why = self.capacity_for(length)
            if not ok:
                raise SessionError(why, 507)
            sid = secrets.token_urlsafe(24)
            d = config.WORK_DIR / sid
            d.mkdir(parents=True)
            (d / "exports").mkdir()
            d.joinpath("source.pst").touch()
            s = Session(id=sid, owner=owner, filename=filename[:255] or "mailbox.pst", length=length, dir=d)
            self.sessions[sid] = s
            log.info("session created size=%d", length)
            return s

    def open_in_place(self, owner: str, path: Path) -> Session:
        """Read a file where it is, without copying it. The file is only ever read."""
        from . import triage

        try:
            path = Path(path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            raise SessionError("That file could not be found.", 404)
        if not path.is_file():
            raise SessionError("Please choose a file, not a folder.", 400)
        if path.suffix.lower() not in (".pst", ".ost"):
            raise SessionError("Please choose an Outlook data file ending in .pst or .ost.", 415)
        work = config.WORK_DIR.resolve()
        if path == work or work in path.parents:
            raise SessionError("That file cannot be opened.", 400)
        try:
            info = triage.inspect(path)
        except OSError:
            raise SessionError("That file could not be opened. It may be in use by Outlook or you may not have permission to read it.", 403)
        length = info.get("size") or 0
        if length <= 0:
            raise SessionError("The file is empty.")
        with self.lock:
            mine = [s for s in self.sessions.values() if s.owner == owner]
            if len(mine) >= config.MAX_SESSIONS_PER_BROWSER:
                raise SessionError("You already have the maximum number of files open. "
                                   "Delete one you no longer need, then try again.", 429)
            for s in mine:
                if s.original == path and s.state != "failed":
                    return s
            ok, why = self.capacity_for(length, config.SPACE_FACTOR - 1)
            if not ok:
                raise SessionError(why, 507)
            sid = secrets.token_urlsafe(24)
            d = config.WORK_DIR / sid
            d.mkdir(parents=True)
            (d / "exports").mkdir()
            s = Session(id=sid, owner=owner, filename=path.name[:255], length=length, dir=d, original=path)
            s.offset = length
            (d / "triage.json").write_text(json.dumps(info))
            self.sessions[sid] = s
            if not info.get("ok"):
                s.state = "failed"
                s.message = info.get("message", "This file cannot be opened.")
            else:
                s.state = "queued"
                self.queue.append(sid)
            log.info("session opened in place size=%d", length)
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
        with self.lock:
            return sorted((s for s in self.sessions.values() if s.owner == owner), key=lambda s: s.created)

    def upload_complete(self, s: Session) -> None:
        with self.lock:
            if s.state == "uploading":
                s.state = "queued"
                self.queue.append(s.id)

    def fail(self, s: Session, message: str) -> None:
        with self.lock:
            s.state = "failed"
            s.message = message
            s.drop_copy()

    def delete(self, s: Session) -> None:
        with self.lock:
            self.sessions.pop(s.id, None)
            try:
                self.queue.remove(s.id)
            except ValueError:
                pass
        self._kill(s)
        shutil.rmtree(s.dir, ignore_errors=True)
        log.info("session deleted")

    def _kill(self, s: Session) -> None:
        procs = [s.proc] + [e.get("proc") for e in s.exports.values()]
        for p in procs:
            if p is not None and p.is_alive():
                p.terminate()
                p.join(5)
                if p.is_alive():
                    p.kill()

    # ------------------------------------------------------------------ jobs
    def _running(self) -> int:
        return sum(1 for s in self.sessions.values() if s.state == "processing")

    def _scheduler(self) -> None:
        while not self._stop.wait(0.5):
            try:
                self._tick()
            except Exception:
                log.exception("scheduler error")

    def _tick(self) -> None:
        with self.lock:
            for s in list(self.sessions.values()):
                if s.state == "processing" and s.proc is not None and not s.proc.is_alive():
                    s.proc.join(0)
                    st = read_json(s.dir / "status.json")
                    if st.get("status") == "ready":
                        s.state = "ready"
                    else:
                        s.state = "failed"
                        s.message = st.get("message") or (
                            "Reading the file stopped unexpectedly. The file may be damaged.")
                        s.drop_copy()
                    s.finished = time.time()
                    s.proc = None
                for e in s.exports.values():
                    p = e.get("proc")
                    if p is not None and not p.is_alive():
                        p.join(0)
                        e["proc"] = None
            while self.queue and self._running() < config.MAX_PARALLEL_JOBS:
                sid = self.queue.popleft()
                s = self.sessions.get(sid)
                if s is None or s.state != "queued":
                    continue
                s.state = "processing"
                s.started = time.time()
                p = _ctx.Process(target=ingest_main,
                                 args=(str(s.dir), config.WORKER_MEMORY_GB, str(s.original) if s.in_place else None),
                                 name=f"pstv-read-{sid[:6]}", daemon=True)
                p.start()
                s.proc = p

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
            return eid

    # ------------------------------------------------------------------ expiry
    def _janitor(self) -> None:
        while not self._stop.wait(20):
            now = time.time()
            with self.lock:
                expired = [s for s in self.sessions.values() if now > s.expires_at()]
            for s in expired:
                log.info("session expired")
                self.delete(s)
            # remove any directory that no longer belongs to a session
            with self.lock:
                known = set(self.sessions)
            try:
                for child in config.WORK_DIR.iterdir():
                    if (child.is_dir() and _ID.match(child.name) and child.name not in known
                            and now - child.stat().st_mtime > 120):
                        shutil.rmtree(child, ignore_errors=True)
            except OSError:
                pass


def _title(filename: str) -> str:
    base = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return base.rsplit(".", 1)[0] if "." in base else base


manager = Manager()
