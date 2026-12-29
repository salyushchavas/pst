"""Code that runs in a separate child process, so a damaged file can never crash the web server."""

from __future__ import annotations

import errno
import json
import multiprocessing
import os
import signal
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

DISK_FULL = "The server ran out of disk space while reading this file. Please try again later or ask IT."
DISK_FULL_EXPORT = "The server ran out of disk space while preparing this download. Please try again later."
NO_MEMORY = "The file needed more memory than this server allows."
# The same on a person's own computer: there is no IT to ask, and they can do something about it.
DISK_FULL_HERE = ("This computer's disk is full, so this file could not be read to the end. Free some space, then open the file "
                  "again.")
DISK_FULL_EXPORT_HERE = "This computer's disk is full, so this download could not be finished. Free some space, then try again."
NO_MEMORY_HERE = ("This file needed more memory than this computer could give. Close other programs, then open the file again.")
EXIT_DISK = 28              # how the reader ends when the disk is too full even to say so

# Run (each in its own try/except) when the web server goes away, just before this child stops. The pre-index
# child registers its docworker pool here, so no document reader is left running on its own.
ON_EXIT: list[Callable[[], None]] = []


def write_json(path: Path, data: dict, attempts: int = 3) -> bool:
    """Replace a small JSON file. Never raises: on Windows the server may have the file open for a moment,
    so it retries a few times and then gives up (a skipped progress update does no harm)."""
    tmp = path.with_name(path.name + ".tmp")
    for i in range(attempts):
        try:
            tmp.write_text(json.dumps(data))
            os.replace(tmp, path)
            return True
        except OSError:
            time.sleep(0.05 * (i + 1))
    return False


def read_json(path: Path) -> dict:
    for i in range(3):
        try:
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except PermissionError:      # Windows: being replaced right now
            time.sleep(0.02 * (i + 1))
        except (OSError, ValueError):
            return {}
    return {}


def _lower_priority() -> None:
    if hasattr(os, "nice"):
        try:
            os.nice(5)
        except OSError:
            pass
    elif sys.platform == "win32":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)   # BELOW_NORMAL_PRIORITY_CLASS
        except Exception:
            pass


def _exit_with_parent() -> None:
    """Stop if the web server goes away, so nothing keeps writing into a folder nobody will clean up."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def watch() -> None:
        parent.join()
        _run_on_exit()
        os._exit(3)

    threading.Thread(target=watch, name="pstv-parent-watch", daemon=True).start()


FREEZE_SECONDS = 90.0
_freeze_out = None          # the file the guard writes to: faulthandler keeps only its number


def _end_when_frozen(seconds: float = FREEZE_SECONDS) -> None:
    """End this process when no other line of Python has run for `seconds`: one search of a text pattern that tries for
    ever, for example, lets no thread run, so a Stop, the turn of another question and a check of the time all wait for it.
    The clock is C's own thread and needs no Python; a thread puts it back every few seconds for as long as it can run.
    Waiting (for the AI, a file, a database, a sandbox) lets threads run and is no freeze. The names of the functions it
    stood in go to the log, never a text."""
    global _freeze_out
    import faulthandler
    try:
        _freeze_out = sys.stderr if sys.stderr is not None and sys.stderr.fileno() >= 0 else None
    except (AttributeError, OSError, ValueError):
        _freeze_out = None
    try:
        if _freeze_out is None:
            _freeze_out = open(os.devnull, "w")         # noqa: SIM115 - held for the life of the process
        faulthandler.dump_traceback_later(seconds, exit=True, file=_freeze_out)
    except (OSError, RuntimeError, ValueError):
        return

    def alive() -> None:
        while True:
            time.sleep(seconds / 6)
            faulthandler.dump_traceback_later(seconds, exit=True, file=_freeze_out)

    threading.Thread(target=alive, name="pstv-freeze-guard", daemon=True).start()


def _run_on_exit() -> None:
    for fn in list(ON_EXIT):
        try:
            fn()
        except Exception:
            pass


def _limit_resources(memory_gb: float) -> None:
    """Best effort: nothing here may stop the job from running."""
    try:
        _lower_priority()
        _exit_with_parent()
        # RLIMIT_AS is enforced on Linux only (macOS refuses it and Windows has no such limit).
        if memory_gb > 0 and sys.platform.startswith("linux"):
            import resource
            limit = int(memory_gb * 1024 ** 3)
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except Exception:
        pass


def _disk_full(exc: BaseException) -> bool:
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return True
    return isinstance(exc, sqlite3.Error) and "full" in str(exc).lower()


def ingest_main(session_dir: str, memory_gb: float, original: str | None = None, arriving: int = 0) -> None:
    """Read the file into mail.db. An uploaded copy (source.pst) is deleted afterwards (or by the server
    once this process has ended, if Windows still holds it); an original opened in place is only read.
    arriving: the size of an upload that is still coming in: it is read as it arrives, and left to the server, which still writes it."""
    _limit_resources(memory_gb)
    d = Path(session_dir)
    source = Path(original) if original else d / "source.pst"

    def drop_copy() -> None:
        if not original and not arriving:
            try:
                source.unlink(missing_ok=True)
            except OSError:
                pass   # still open on Windows: the server deletes it when this process has ended

    def progress(p: dict) -> None:
        write_json(d / "progress.json", p)

    try:
        from .extract import Extractor, UserFacingError
    except Exception:
        traceback.print_exc(file=sys.stderr)
        write_json(d / "status.json", {"status": "failed", "message": "The file reader could not start."}, attempts=10)
        return
    try:
        from .readalong import Arrived
        stats = Extractor(source, d, progress, Arrived(d, arriving) if arriving else None).run()
    except UserFacingError as exc:
        drop_copy()
        write_json(d / "status.json", {"status": "failed", "message": str(exc)}, attempts=10)
        return
    except Exception as exc:
        if isinstance(exc, MemoryError) and not str(exc).startswith("pypff"):   # libpff says so of a damaged file too
            write_json(d / "status.json", {"status": "failed", "reason": "memory", "message": NO_MEMORY}, attempts=10)
            return
        if _disk_full(exc):
            if not write_json(d / "status.json", {"status": "failed", "reason": "disk", "message": DISK_FULL}, attempts=10):
                os._exit(EXIT_DISK)
            return
        traceback.print_exc(file=sys.stderr)
        write_json(d / "status.json", {"status": "failed",
                                       "message": "The file could not be read completely. It may be damaged."}, attempts=10)
        return
    # Everything needed for viewing is now extracted: remove the uploaded copy at once.
    drop_copy()
    write_json(d / "status.json", {"status": "ready", "stats": stats}, attempts=10)


def export_main(session_dir: str, export_id: str, fmt: str, params: dict, title: str, memory_gb: float, mode: str = "server") -> None:
    _limit_resources(memory_gb)
    d = Path(session_dir)
    out = d / "exports" / f"{export_id}.zip"
    state = d / "exports" / f"{export_id}.json"

    def progress(p: dict) -> None:
        write_json(state, {"status": "running", **p})

    try:
        from .export import Exporter
        result = Exporter(d, out, params, fmt, progress, title).run()
    except Exception as exc:
        if not _disk_full(exc):
            traceback.print_exc(file=sys.stderr)
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        full = DISK_FULL_EXPORT if mode == "server" else DISK_FULL_EXPORT_HERE
        write_json(state, {"status": "failed", "message": full if _disk_full(exc)
                           else "The download could not be prepared."}, attempts=10)
        return
    write_json(state, {"status": "ready", **result}, attempts=10)


# ---------------------------------------------------------------------- Ask: pre-index and AI children
def _report(exc: BaseException, debug: bool) -> None:
    """Last-resort report of the Ask children: only the error's type, never its message (it could quote mailbox
    text). The full traceback is written only when the parent asked for it (local mode with PSTV_ASK_DEBUG=1)."""
    try:
        if debug:
            traceback.print_exception(exc, file=sys.stderr)
        else:
            sys.stderr.write(type(exc).__name__ + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _index_error(exc: BaseException) -> str:
    """The short code kept in index/status.json for a failed pre-index (never a message)."""
    if isinstance(exc, MemoryError):
        return "memory"
    if _disk_full(exc):
        return "disk"
    if type(exc).__module__.rsplit(".", 1)[-1] in ("docworker", "doctext"):
        return "docs"
    return "internal"


def run_preindex(session_dir: str, opts: dict, debug: bool, *, on_pool: Callable | None = None) -> bool:
    """Build index/index.db and keep index/status.json up to date; True when the index is ready.

    preindex_main runs this in its own process. Tests may run it in a thread (it installs no signal handler)."""
    d = Path(session_dir)
    idx = d / "index"
    idx.mkdir(mode=0o700, exist_ok=True)
    path = idx / "status.json"
    status = {"state": "building", "stage": "", "done": 0, "total": 0, "started": time.time(), "finished": None,
              "stats": {}, "error": None, "attempts": int(read_json(path).get("attempts") or 0) + 1}
    write_json(path, status, attempts=10)

    def progress(stage: str, done: int, total: int) -> None:
        status.update(stage=str(stage), done=int(done or 0), total=int(total or 0))
        write_json(path, status)

    try:
        from . import preindex
        stats = preindex.build(d, preindex.PreindexOptions(**opts), progress, on_pool=on_pool)
    except Exception as exc:
        _report(exc, debug)
        status.update(state="failed", error=_index_error(exc), finished=time.time())
        write_json(path, status, attempts=10)
        return False
    status.update(state="ready", stage="done", done=status["total"], finished=time.time(),
                  stats=stats if isinstance(stats, dict) else {})
    write_json(path, status, attempts=10)
    return True


def ahead_main(session_dir: str, opts: dict, debug: bool) -> None:
    """Child process: read the attached files while the mailbox is still being read (docsahead.py). It only saves time: whatever goes
    wrong here, the index is built all the same."""
    from . import config
    _limit_resources(config.WORKER_MEMORY_GB)
    try:
        from . import docsahead, preindex
        docsahead.run(Path(session_dir), preindex.PreindexOptions(**opts), _own_pool)
    except Exception as exc:
        _report(exc, debug)


def preindex_main(session_dir: str, opts: dict, debug: bool) -> None:
    """Child process: build the Ask pre-index of one mailbox (no AI)."""
    from . import config
    _limit_resources(config.WORKER_MEMORY_GB)
    try:
        run_preindex(session_dir, opts, debug, on_pool=_own_pool)
    except Exception as exc:          # run_preindex reports its own failures; this is the last resort
        _report(exc, debug)


def _own_pool(pool) -> None:
    # The docworkers run in their own process groups: stop them when this child is told to stop or when the
    # web server goes away, so no document reader outlives the mailbox it was reading. (preindex.build keeps
    # index/preindex.json, the list of their live groups, up to date itself.)
    ON_EXIT.append(pool.close)

    def on_term(_signum, _frame) -> None:
        try:
            pool.close()
        finally:
            os._exit(0)

    signal.signal(signal.SIGTERM, on_term)


def ask_main(ask_dir: str, session_dir: str, ledger: str, deadline: float, ai: dict | None, debug: bool,
             mode: str = "server") -> None:
    """Child process: answer one question (the only place the AI service is called). mode: config.MODE of the server that started it
    (a new process reads config afresh, as "local", and the AI's Python then ran without the system's sandbox where that could not start). The exit code tells the server
    what happened next: 0 done, 10 paused, 11 session ending, 12 taking turns; anything else is a crash."""
    code = 1
    try:
        from . import config
        config.MODE = mode
        _limit_resources(config.WORKER_MEMORY_GB)
        _end_when_frozen()
        from . import askjob, llm
        provider = llm.make_provider(ai) if ai else None
        ai = None                     # the key now lives only inside the provider
        code = askjob.run(Path(ask_dir), Path(session_dir), provider=provider, ledger_path=Path(ledger),
                          deadline=deadline, debug=debug)
    except Exception as exc:
        _report(exc, debug)
        code = 1
    sys.exit(code if isinstance(code, int) else 1)
