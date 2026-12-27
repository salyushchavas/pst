"""Separate processes that read attachment text, so a damaged or hostile file can never hang or crash the
index builder.

Each worker is `python -I -c BOOT <package folder> <memory GB>`. It reads one JSON request per line on stdin
({"path","ext","limit","pdf_pages","ocr_seconds"}) and answers with one JSON line of DocResult fields. A request
{"op": "sheets", "path", "ext"} (every row of a spreadsheet, sheets.read) is answered with one {"tab": ...} line
per sheet as it is read, then one {"end": {"status", "note"}} line, so the index builder holds one sheet at a
time. A request {"op": "tables", "path"} (the tables and fields of a PDF, pdftables.read) is answered with one line.
A worker that takes longer than the deadline is killed together with its process group and replaced.

A file inside another that a reader can only open by name (a spreadsheet in a zip) is written for a moment to the
worker's own private temporary folder (PSTV_DOC_TMP), which is removed when the worker is killed or replaced, so a
worker killed in the middle leaves nothing behind."""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from . import doctext, pdftables, sheets

BOOT = "import sys; sys.path.insert(0, sys.argv[1]); from pstviewer.docworker import main; main()"
_SECRET_ENV = ("GROQ_API_KEY", "PSTV_ASK_CODE", "PSTV_ACCESS_CODE")
_FIELDS = ("status", "text", "pages_read", "hidden_text", "note", "pages_total", "also")


def _limit_memory(memory_gb: float) -> None:
    # RLIMIT_AS is enforced on Linux only (macOS refuses it and Windows has no such limit).
    if memory_gb > 0 and sys.platform.startswith("linux"):
        try:
            import resource
            limit = int(memory_gb * 1024 ** 3)
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (ValueError, OSError):
            pass


def _send(stdout, obj: dict) -> None:
    stdout.write(json.dumps(obj, ensure_ascii=True).encode("ascii") + b"\n")
    stdout.flush()


def _answer_sheets(req: dict, stdout) -> bool:
    """Every sheet of a spreadsheet, one line per tab, then the end line. True: exit afterwards (out of memory)."""
    try:
        book = sheets.read(Path(req["path"]), str(req["ext"]),
                           on_tab=lambda tab: _send(stdout, {"tab": sheets.tab_to_json(tab)}))
        end, exit_after = {"status": book.status, "note": book.note}, False
    except MemoryError:
        end, exit_after = {"status": "too_large", "note": "memory"}, True
    except Exception:
        end, exit_after = {"status": "failed", "note": "worker"}, False
    _send(stdout, {"end": end})
    return exit_after


def main() -> None:
    """Worker loop: one request line in, one result line out (several for a spreadsheet's sheets), until stdin
    closes."""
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
            if isinstance(req, dict) and req.get("op") == "sheets":
                if _answer_sheets(req, stdout):
                    return
                continue
            if isinstance(req, dict) and req.get("op") == "tables":
                _send(stdout, pdftables.to_json(pdftables.read(Path(req["path"]))))
                continue
            limit = max(1, int(req["limit"]))
            result = doctext.extract(Path(req["path"]), str(req["ext"]), limit=limit, pdf_pages=int(req["pdf_pages"]),
                                     ocr_seconds=float(req.get("ocr_seconds") or 0))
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


def _worker_env(tmp: str = "") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SECRET_ENV}
    if tmp:
        env["PSTV_DOC_TMP"] = tmp
    return env


class _Worker:
    """One worker process and the thread that reads its answers."""

    def __init__(self, memory_gb: float, root: Path | None = None):
        pkg_parent = Path(doctext.__file__).resolve().parent.parent
        self.tmp = tempfile.mkdtemp(prefix="pstv-docs-", dir=root)       # 0700; see the module docstring
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-c", BOOT, str(pkg_parent), str(memory_gb)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=_worker_env(self.tmp), start_new_session=True)
        except BaseException:
            shutil.rmtree(self.tmp, ignore_errors=True)
            raise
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
        shutil.rmtree(self.tmp, ignore_errors=True)


class DocPool:
    """A fixed number of worker processes. extract() is thread-safe: each call borrows one idle worker."""

    def __init__(self, n: int, seconds: float, memory_gb: float, on_change: Callable[[list[int]], None], root: Path | None = None):
        """root: where the workers' private folders are made. In the session's own folder one left by a hard kill goes with the session."""
        self.root = root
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
        w = _Worker(self.memory_gb, *([self.root] if self.root else []))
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

    def extract(self, path: Path, ext: str, *, limit: int, pdf_pages: int,
                ocr_seconds: float = 0.0) -> doctext.DocResult:
        """The file's text, read by a worker within the deadline (plus ocr_seconds, the time pictures and scanned
        pages may take with OCR). A worker that runs out of time is killed and replaced, and the result is
        status too_slow."""
        if self._closed:
            return doctext.DocResult("failed", "", 0, False, "closed")
        w = self._borrow()
        if self._closed:
            return doctext.DocResult("failed", "", 0, False, "closed")
        if w is not None and not w.alive():
            w = self._replace(w)
        if w is None:
            return doctext.DocResult("failed", "", 0, False, "closed" if self._closed else "no worker")
        ocr_seconds = max(0.0, float(ocr_seconds))
        request = json.dumps({"path": str(path), "ext": ext, "limit": int(limit), "pdf_pages": int(pdf_pages),
                              "ocr_seconds": ocr_seconds})
        answer: bytes | None
        try:
            w.proc.stdin.write(request.encode("utf-8") + b"\n")
            w.proc.stdin.flush()
            answer = w.answers.get(timeout=self.seconds + ocr_seconds)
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

    def tables(self, path: Path, *, seconds: float) -> "pdftables.Book":
        """The tables and fields of a PDF, read by a worker within `seconds`; one that runs out of time is killed and replaced."""
        w = None if self._closed else self._borrow()
        if w is not None and not self._closed and not w.alive():
            w = self._replace(w)
        if w is None or self._closed:
            return pdftables.Book("failed", "closed" if self._closed else "no worker")
        book, answered = pdftables.Book("failed", "worker"), False
        try:
            w.proc.stdin.write(json.dumps({"op": "tables", "path": str(path)}).encode("utf-8") + b"\n")
            w.proc.stdin.flush()
            answer = w.answers.get(timeout=max(1.0, float(seconds)))
            answered = answer is not None
            if answered:
                book = pdftables.from_json(json.loads(answer))
        except queue.Empty:
            book = pdftables.Book("too_slow", "deadline")
        except OSError:
            pass
        except (ValueError, KeyError, TypeError, IndexError):
            book = pdftables.Book("failed", "answer")
        if not answered:
            w = self._replace(w)
        if w is not None:
            self._idle.put(w)
        return book

    def sheets(self, path: Path, ext: str, on_tab: Callable[["sheets.Tab"], None], *,
               seconds: float) -> "sheets.Workbook":
        """Every sheet of a spreadsheet, read by a worker: each tab is passed to on_tab (on this thread) as it
        arrives. The whole file must be read within `seconds`; a worker that runs out of time is killed and
        replaced, and the result is status too_slow (the tabs already passed on stay). The Workbook returned
        has no tabs, only the file's status and counts."""
        if self._closed:
            return sheets.Workbook("failed", note="closed")
        w = self._borrow()
        if self._closed:
            return sheets.Workbook("failed", note="closed")
        if w is not None and not w.alive():
            w = self._replace(w)
        if w is None:
            return sheets.Workbook("failed", note="closed" if self._closed else "no worker")
        book = sheets.Workbook("ok")
        deadline = time.monotonic() + max(1.0, float(seconds))
        done = False
        try:
            try:
                w.proc.stdin.write(json.dumps({"op": "sheets", "path": str(path), "ext": ext}).encode("utf-8") + b"\n")
                w.proc.stdin.flush()
            except (OSError, ValueError):
                book.status, book.note = "failed", "worker"
                return book
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    book.status, book.note = "too_slow", "deadline"
                    return book
                try:
                    answer = w.answers.get(timeout=left)
                except queue.Empty:
                    book.status, book.note = "too_slow", "deadline"
                    return book
                if answer is None:          # the worker died (memory limit, crash)
                    book.status, book.note = "failed", "worker"
                    return book
                try:
                    data = json.loads(answer)
                    if "end" in data:
                        end = data["end"]
                        book.status, book.note = str(end["status"])[:20], str(end.get("note") or "")[:40]
                        done = True
                        return book
                    tab = sheets.tab_from_json(data["tab"])
                except (ValueError, KeyError, TypeError, IndexError):
                    book.status, book.note = "failed", "answer"
                    return book
                book.n_tabs += 1
                book.n_rows += tab.n_rows
                on_tab(tab)         # the caller's errors are its own: raised (the worker is replaced below)
        finally:
            if done:
                self._idle.put(w)
            else:       # lines may still be on their way: this worker is not given another file
                replacement = self._replace(w)
                if replacement is not None:
                    self._idle.put(replacement)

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
                                 pages_total=int(data.get("pages_total") or 0), also=str(data.get("also") or "")[:2000])
    except (ValueError, KeyError, TypeError):
        return doctext.DocResult("failed", "", 0, False, "answer")


__all__ = ["BOOT", "DocPool", "main"]
