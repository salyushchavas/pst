"""Separate processes that read attachment text, so a damaged or hostile file can never hang or crash the
index builder.

Each worker is `python -I -c BOOT <package folder> <memory GB>`. It reads one JSON request per line on stdin
({"path","ext","limit","pdf_pages"}) and answers with one JSON line of DocResult fields. A worker that takes
longer than the deadline is killed together with its process group and replaced."""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import doctext

BOOT = "import sys; sys.path.insert(0, sys.argv[1]); from pstviewer.docworker import main; main()"
_SECRET_ENV = ("GROQ_API_KEY", "PSTV_ASK_CODE", "PSTV_ACCESS_CODE")
_FIELDS = ("status", "text", "pages_read", "hidden_text", "note", "pages_total")


def _limit_memory(memory_gb: float) -> None:
    # RLIMIT_AS is enforced on Linux only (macOS refuses it and Windows has no such limit).
    if memory_gb > 0 and sys.platform.startswith("linux"):
        try:
            import resource
            limit = int(memory_gb * 1024 ** 3)
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (ValueError, OSError):
            pass


def main() -> None:
    """Worker loop: one request line in, one result line out, until stdin closes."""
    try:
        memory_gb = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
    except ValueError:
        memory_gb = 0.0
    _limit_memory(memory_gb)
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        line = stdin.readline()
        if not line:
            return
        exit_after = False
        try:
            req = json.loads(line)
            limit = max(1, int(req["limit"]))
            result = doctext.extract(Path(req["path"]), str(req["ext"]), limit=limit, pdf_pages=int(req["pdf_pages"]))
            out = {k: getattr(result, k) for k in _FIELDS}
            out["text"] = out["text"][:limit]
        except MemoryError:
            out = {"status": "too_large", "text": "", "pages_read": 0, "hidden_text": False, "note": "memory"}
            exit_after = True     # memory may be fragmented: let the pool start a fresh worker
        except Exception:
            out = {"status": "failed", "text": "", "pages_read": 0, "hidden_text": False, "note": "worker"}
        stdout.write(json.dumps(out, ensure_ascii=True).encode("ascii") + b"\n")
        stdout.flush()
        if exit_after:
            return


def _worker_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _SECRET_ENV}


class _Worker:
    """One worker process and the thread that reads its answers."""

    def __init__(self, memory_gb: float):
        pkg_parent = Path(doctext.__file__).resolve().parent.parent
        self.proc = subprocess.Popen(
            [sys.executable, "-I", "-c", BOOT, str(pkg_parent), str(memory_gb)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=_worker_env(), start_new_session=True)
        self.answers: queue.Queue[bytes | None] = queue.Queue()
        threading.Thread(target=self._read, name="pstv-docworker-read", daemon=True).start()

    @property
    def pgid(self) -> int:
        return self.proc.pid    # start_new_session: the worker leads its own process group

    def _read(self) -> None:
        out = self.proc.stdout
        try:
            for line in iter(out.readline, b""):
                self.answers.put(line)
        except (OSError, ValueError):
            pass
        self.answers.put(None)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> None:
        if os.name == "posix":
            try:
                os.killpg(self.pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            self.proc.kill()
        except OSError:
            pass
        for pipe in (self.proc.stdin, self.proc.stdout):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass


class DocPool:
    """A fixed number of worker processes. extract() is thread-safe: each call borrows one idle worker."""

    def __init__(self, n: int, seconds: float, memory_gb: float, on_change: Callable[[list[int]], None]):
        self.n = max(1, int(n))
        self.seconds = max(1.0, float(seconds))
        self.memory_gb = float(memory_gb)
        self.on_change = on_change
        self._lock = threading.RLock()     # re-entrant: close() may run in a signal handler on this thread
        self._closed = False
        self._starting = 0                 # workers being started by _borrow, counted against n
        self._workers: list[_Worker] = []
        self._idle: queue.Queue[_Worker] = queue.Queue()
        try:
            for _ in range(self.n):
                w = self._start()
                self._idle.put(w)
        except Exception:
            self.close()
            raise

    @property
    def pgids(self) -> list[int]:
        with self._lock:
            return [w.pgid for w in self._workers if w.alive()]

    def _changed(self) -> None:
        try:
            self.on_change(self.pgids)
        except Exception:
            pass    # a progress file that cannot be written must not stop the reading

    def _start(self) -> _Worker:
        w = _Worker(self.memory_gb)
        with self._lock:
            if self._closed:
                w.kill()
                raise RuntimeError("the document reader was closed")
            self._workers.append(w)
        self._changed()
        return w

    def _replace(self, w: _Worker) -> _Worker | None:
        w.kill()
        with self._lock:
            if w in self._workers:
                self._workers.remove(w)
            closed = self._closed
        self._changed()
        if closed:
            return None
        try:
            return self._start()
        except Exception:
            return None

    def _borrow(self) -> _Worker | None:
        """An idle worker. A slot whose worker could not be restarted is filled again here, so the pool never
        waits for a worker that does not exist. None when the pool is closed, when no worker can be started,
        or when none comes free in time (each read ends within `seconds`, so that means something is stuck)."""
        deadline = time.monotonic() + 2 * self.seconds + 5
        while not self._closed:
            try:
                return self._idle.get(timeout=0.5)
            except queue.Empty:
                pass
            with self._lock:
                short = not self._closed and len(self._workers) + self._starting < self.n
                none_left = not self._workers
                if short:
                    self._starting += 1
            if short:
                try:
                    return self._start()
                except Exception:
                    if none_left:
                        return None
                finally:
                    with self._lock:
                        self._starting -= 1
            if time.monotonic() > deadline:
                return None
        return None

    def extract(self, path: Path, ext: str, *, limit: int, pdf_pages: int) -> doctext.DocResult:
        """The file's text, read by a worker within the deadline. A worker that runs out of time is killed
        and replaced, and the result is status too_slow."""
        if self._closed:
            return doctext.DocResult("failed", "", 0, False, "closed")
        w = self._borrow()
        if self._closed:
            return doctext.DocResult("failed", "", 0, False, "closed")
        if w is not None and not w.alive():
            w = self._replace(w)
        if w is None:
            return doctext.DocResult("failed", "", 0, False, "closed" if self._closed else "no worker")
        request = json.dumps({"path": str(path), "ext": ext, "limit": int(limit), "pdf_pages": int(pdf_pages)})
        answer: bytes | None
        try:
            w.proc.stdin.write(request.encode("utf-8") + b"\n")
            w.proc.stdin.flush()
            answer = w.answers.get(timeout=self.seconds)
        except queue.Empty:
            replacement = self._replace(w)
            if replacement is not None:
                self._idle.put(replacement)
            return doctext.DocResult("too_slow", "", 0, False, "deadline")
        except (OSError, ValueError):
            answer = None
        if answer is None:      # the worker died (memory limit, crash)
            replacement = self._replace(w)
            if replacement is not None:
                self._idle.put(replacement)
            return doctext.DocResult("failed", "", 0, False, "worker")
        self._idle.put(w)
        return _result(answer, limit)

    def close(self) -> None:
        """Kill every worker's process group. Safe to call more than once, and from a signal handler."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            workers = list(self._workers)
            self._workers.clear()
        for w in workers:
            w.kill()
        # wake any thread still waiting for an idle worker
        for w in workers:
            self._idle.put(w)
        self._changed()

    def __enter__(self) -> "DocPool":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _result(answer: bytes, limit: int) -> doctext.DocResult:
    try:
        data = json.loads(answer)
        return doctext.DocResult(status=str(data["status"]), text=str(data.get("text") or "")[:limit],
                                 pages_read=int(data.get("pages_read") or 0),
                                 hidden_text=bool(data.get("hidden_text")), note=str(data.get("note") or "")[:40],
                                 pages_total=int(data.get("pages_total") or 0))
    except (ValueError, KeyError, TypeError):
        return doctext.DocResult("failed", "", 0, False, "answer")


__all__ = ["BOOT", "DocPool", "main"]
