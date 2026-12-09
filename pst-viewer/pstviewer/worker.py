"""Code that runs in a separate child process, so a damaged file can never crash the web server."""

from __future__ import annotations

import errno
import json
import multiprocessing
import os
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path

DISK_FULL = "The server ran out of disk space while reading this file. Please try again later or ask IT."
DISK_FULL_EXPORT = "The server ran out of disk space while preparing this download. Please try again later."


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
        os._exit(3)

    threading.Thread(target=watch, name="pstv-parent-watch", daemon=True).start()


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


def ingest_main(session_dir: str, memory_gb: float, original: str | None = None) -> None:
    """Read the file into mail.db. An uploaded copy (source.pst) is deleted afterwards (or by the server
    once this process has ended, if Windows still holds it); an original opened in place is only read."""
    _limit_resources(memory_gb)
    d = Path(session_dir)
    source = Path(original) if original else d / "source.pst"

    def drop_copy() -> None:
        if not original:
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
        stats = Extractor(source, d, progress).run()
    except UserFacingError as exc:
        drop_copy()
        write_json(d / "status.json", {"status": "failed", "message": str(exc)}, attempts=10)
        return
    except MemoryError:
        write_json(d / "status.json", {"status": "failed", "reason": "memory",
                                       "message": "The file needed more memory than this server allows."}, attempts=10)
        return
    except Exception as exc:
        if _disk_full(exc):
            write_json(d / "status.json", {"status": "failed", "reason": "disk", "message": DISK_FULL}, attempts=10)
            return
        traceback.print_exc(file=sys.stderr)
        write_json(d / "status.json", {"status": "failed",
                                       "message": "The file could not be read completely. It may be damaged."}, attempts=10)
        return
    # Everything needed for viewing is now extracted: remove the uploaded copy at once.
    drop_copy()
    write_json(d / "status.json", {"status": "ready", "stats": stats}, attempts=10)


def export_main(session_dir: str, export_id: str, fmt: str, params: dict, title: str, memory_gb: float) -> None:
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
        write_json(state, {"status": "failed", "message": DISK_FULL_EXPORT if _disk_full(exc)
                           else "The download could not be prepared."}, attempts=10)
        return
    write_json(state, {"status": "ready", **result}, attempts=10)
