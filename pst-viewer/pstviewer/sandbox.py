"""The Python sandbox: runs code the AI wrote (to compute, analyse and transform saved result sets) in a separate,
locked-down process, and hands back its output, new tables (with their sources) and chart specs. No AI here.

The code is untrusted: it is written by a model that reads documents, so text planted in an email can steer it.
It therefore runs behind layers, any one of which stops the common escapes, and the OS layer stops them even if
the code gets past the others:

1. a separate process (`python -I -S -B`, the app's own interpreter: a real one in the desktop downloads, the
   Docker image and dev), started with an empty environment (no API keys, no PSTV_* settings, no proxies), in a
   fresh working folder that holds only the inputs, already inside the OS layer (4) from its first instruction;
2. limits: wall time and memory watched from here (the child's real memory is read from the kernel, because macOS
   does not enforce RLIMIT_AS), CPU time, file size, open files and no core dumps set in the child (and address
   space on Linux), total size of the folder watched from here, stdout/stderr capped;
3. an audit hook installed before the code runs (sandboxrun.py): no network, no processes, no ctypes, no frame
   or object introspection, no file access outside the folder except reading the Python installation;
4. the OS layer (sandboxos.py): Seatbelt on macOS (the child is started by sandbox-exec), seccomp-BPF and
   Landlock on Linux (a launcher applies them and execs the child), so ctypes is never loaded where the code runs.
   Which one was in force is recorded on every run (Result.os_layer), from the child's first status line, written
   before the code starts; PSTV_SANDBOX_STRICT=1 refuses to run code without a layer that isolates files.

Status comes back over a pipe the parent reads as it goes (never a file the code could rewrite): the layer, each
blocked attempt and limit, and an end line with a nonce the code never sees and the hook's own tally, so a run whose
code closed or replaced that channel, or kept reports from arriving, is reported as such instead of looking clean.
Lines the code writes there are never trusted, and long or odd ones are not even parsed.

Windows is off for now (_platform_unready): the child there would have no status channel and fewer limits.

Inputs are written to the folder as JSON lines (one file per table, each row its values, its sources and, where
known, its per-cell evidence). Inside, `table(name)` gives the rows as dicts with their `_src` (and `_cells` where
the input has cell evidence), `save_table(name, rows)` keeps `_src` and `_cells` when the rows carry them, `chart(spec)` records a chart, `db()`/`sql()` give an in-memory SQLite over the inputs, and the value parsers of
the SQL tool (num, iso_date, ...) behave exactly as in SQL. Nothing the child writes is trusted: result files are
read with size caps and checked here.

    with sandbox.run(code, sandbox.inputs_from(ws, ["invoices"])) as res:
        text_for_ai = res.text(mask=masker.mask)
        infos = sandbox.save_results(ws, res, code=code, inputs=["invoices"], ask=ask_id)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from . import config, sandboxos

log = logging.getLogger("pstviewer.sandbox")

MAX_CODE_CHARS = 200_000
MAX_SECONDS = 600.0
MAX_MEMORY_MB = 16_384
MAX_RESULT_FILE = 16 * 1024 * 1024        # out/result.json
MAX_LINE_BYTES = 256 * 1024 * 1024        # one row of an output table
MAX_ERROR_CHARS = 20_000
MAX_COLUMN_CHARS = 200                    # a longer column name is refused by save_table
POLL = 0.02                               # seconds between checks of the child
FOLDER_EVERY = 0.25                       # seconds between measurements of the folder's size
LIMIT_NAMES = ("time", "cpu", "memory", "output", "file_size", "folder", "files", "threads", "recursion",
               "tables", "charts", "stopped")
_TABLE_FILE = re.compile(r"t\d{1,6}\.jsonl\Z")


@dataclass
class Limits:
    """What one run may use. Out-of-range values are brought into range (clamped), never refused."""
    seconds: float = 30.0              # wall time, from start to end
    cpu_seconds: float | None = None   # CPU time (default: the wall time)
    memory_mb: int = 1024              # real memory of the child
    file_mb: int = 512                 # the largest file the code may write
    folder_mb: int = 1024              # everything the code writes in its folder together
    open_files: int = 128
    threads: int = 8                   # threads the code may start
    max_files: int = 2_000             # new files the code may create
    output_chars: int = 1_000_000      # stdout and stderr each, kept whole up to this
    ai_chars: int = 8_000              # of stdout (and of stderr) shown to the AI
    max_tables: int = 50
    max_charts: int = 20

    def clamped(self) -> "Limits":
        s = max(1.0, min(float(self.seconds), MAX_SECONDS))
        cpu = s if self.cpu_seconds is None else max(1.0, min(float(self.cpu_seconds), MAX_SECONDS))
        return Limits(seconds=s, cpu_seconds=cpu, memory_mb=max(64, min(int(self.memory_mb), MAX_MEMORY_MB)),
                      file_mb=max(1, min(int(self.file_mb), 8192)),
                      folder_mb=max(1, min(int(self.folder_mb), 16_384)),
                      open_files=max(32, min(int(self.open_files), 4096)),
                      threads=max(0, min(int(self.threads), 256)),
                      max_files=max(10, min(int(self.max_files), 100_000)),
                      output_chars=max(1_000, min(int(self.output_chars), 64_000_000)),
                      ai_chars=max(200, min(int(self.ai_chars), 200_000)),
                      max_tables=max(1, min(int(self.max_tables), 500)),
                      max_charts=max(0, min(int(self.max_charts), 200)))


@dataclass
class InputTable:
    """A table handed to the code. rows: (values, src) pairs, (values, src, cells) triples, or workspace Row
    objects (values, src and cells: per-cell evidence {column: {"src", "flag", "also", "note"}})."""
    name: str
    columns: list[str]
    rows: Iterable
    title: str = ""
    content_hash: str = ""


def inputs_from(ws, names: Sequence[str]) -> list[InputTable]:
    """The named result sets of a chat's workspace as inputs (rows streamed, never all in memory). Raises
    workspace.WorkspaceError for a name the chat does not have."""
    out = []
    for name in names:
        info = ws._need(name)
        out.append(InputTable(name=info.name, columns=list(info.columns), title=info.title,
                              content_hash=info.content_hash, rows=ws.iter_rows(info.name)))
    return out


def calc_key(code: str, inputs: Sequence[InputTable]) -> str:
    """The reuse key of a run (the calculation log, L5): the same code over inputs with the same content gives the
    same answer, so a stored run with this key can be reused."""
    h = hashlib.sha256(code.encode("utf-8", "surrogatepass"))
    for t in inputs:
        h.update(b"\x00" + t.name.encode("utf-8", "surrogatepass") + b"\x01" + (t.content_hash or "?").encode())
    return h.hexdigest()


@dataclass
class OutTable:
    """A table the code saved. Its rows are read from the run's folder on demand (Result.close removes it)."""
    name: str
    title: str
    columns: list[str]
    n_rows: int
    rows_with_src: int
    path: Path
    counts: dict = field(default_factory=dict)

    def rows(self) -> Iterator[tuple[list, list[str]]]:
        """(values, src) for every row (records() also gives the per-cell evidence)."""
        for vals, src, _cells in self.records():
            yield vals, src

    def records(self) -> Iterator[tuple[list, list[str], dict | None]]:
        """(values, src, cells) for every row, checked: values are plain scalars (anything else becomes its JSON
        text); src is a list of strings passed on whole (the workspace checks each ref, keeps at most its own cap
        per row and counts the rest); cells the row's per-cell evidence or None."""
        width = len(self.columns)
        with open(self.path, "rb") as f:
            for raw in f:
                if len(raw) > MAX_LINE_BYTES:
                    raise ValueError("a row of the code's table is too long")
                try:
                    vals, src, *more = json.loads(raw)
                except (ValueError, TypeError):
                    raise ValueError("the code's table file is damaged") from None
                if not isinstance(vals, list):
                    raise ValueError("the code's table file is damaged")
                cells = more[0] if more and isinstance(more[0], dict) and more[0] else None
                yield [_scalar(v) for v in vals[:width]] + [None] * (width - len(vals)), \
                    [str(x) for x in src] if isinstance(src, list) else [], cells


def _count_rows(table: OutTable) -> tuple[int, int]:
    """(rows, rows with sources) of a saved table, read from its file: the shape records() needs is checked (a
    damaged file raises ValueError), the values are left for records() to check when the table is saved."""
    n = with_src = 0
    loads = json.loads
    with open(table.path, "rb") as f:
        for raw in f:
            if len(raw) > MAX_LINE_BYTES:
                raise ValueError("a row of the code's table is too long")
            try:
                rec = loads(raw)
            except (ValueError, TypeError):
                raise ValueError("the code's table file is damaged") from None
            if type(rec) is not list or not rec or type(rec[0]) is not list:
                raise ValueError("the code's table file is damaged")
            n += 1
            with_src += len(rec) > 1 and type(rec[1]) is list and bool(rec[1])
    return n, with_src


def _scalar(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, dict) and set(v) == {"$bytes"} and isinstance(v["$bytes"], str):
        import base64
        try:
            return base64.b64decode(v["$bytes"], validate=True)
        except (ValueError, TypeError):
            return None
    return json.dumps(v, ensure_ascii=False)


@dataclass
class Result:
    ok: bool
    error: str | None = None
    error_type: str | None = None
    stdout: str = ""
    stderr: str = ""
    stdout_cut: bool = False
    stderr_cut: bool = False
    tables: list[OutTable] = field(default_factory=list)
    charts: list[dict] = field(default_factory=list)
    os_layer: str = "none"
    layers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    seconds: float = 0.0
    cpu_seconds: float | None = None
    startup_seconds: float | None = None
    peak_memory_mb: float | None = None
    limits_hit: list[str] = field(default_factory=list)
    blocked: list[dict] = field(default_factory=list)
    n_blocked: int = 0
    status_lost: bool = False                 # the code closed or replaced the status channel
    exit_code: int | None = None
    limits: Limits | None = None
    work_dir: Path | None = None
    _run_dir: Path | None = None

    def close(self) -> None:
        """Remove the run's folder (its output tables go with it: save them first)."""
        if self._run_dir is not None:
            _remove_tree(self._run_dir)
            self._run_dir = None

    def __enter__(self) -> "Result":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def text(self, max_chars: int | None = None, mask: Callable[[str], str] | None = None) -> str:
        """The run for the AI: what happened, limits reached, blocked attempts, the output (capped: the start and
        the end), the error and what was saved. mask is applied to everything the code printed and then to the whole
        text (table, column and chart names come from the code and the data too). Blocked event names arrive on a
        pipe the code can write to, so only plain event names are shown (letters, dots and underscores), never what
        a line made up."""
        lim = self.limits or Limits()
        room = max_chars or lim.ai_chars
        m = mask or (lambda s: s)
        head = "Python finished" if self.ok else "Python stopped with an error"
        lines = [f"{head} in {self.seconds:.2f} s (OS sandbox: {self.os_layer})."]
        if self.os_layer != sandboxos.LAYER_NONE and not sandboxos.file_isolated(self.os_layer):
            lines.append("Note: the OS sandbox here does not isolate files (no Landlock); files outside the folder "
                         "are kept out by the Python layer only.")
        if self.status_lost:
            lines.append("WARNING: the code closed or replaced the sandbox's status channel, or kept its reports "
                         "from arriving; blocked attempts are not all known, and this run is not trusted.")
        for note in self.notes:
            if "does not isolate files" not in note:      # said just above
                lines.append(f"Note: {note}")
        if self.limits_hit:
            lines.append("Limits reached: " + ", ".join(_limit_text(x, lim) for x in self.limits_hit) + ".")
        if self.n_blocked:
            kinds = sorted({_event_name(b.get("event", "")) for b in self.blocked})
            lines.append(f"Blocked by the sandbox: {self.n_blocked} attempt(s) ({', '.join(kinds[:8])}). The "
                         "sandbox has no network, no other programs and no files outside its folder.")
        for label, text, cut in (("Output", self.stdout, self.stdout_cut), ("Errors printed", self.stderr,
                                                                             self.stderr_cut)):
            if text:
                lines.append(f"{label} ({len(text):,} characters{', cut at the limit' if cut else ''}):")
                lines.append(_head_tail(m(text), room))
        if self.error:
            lines.append("Error:\n" + _head_tail(m(self.error), max(2_000, room // 2)))
        for t in self.tables:
            cols = ", ".join(_meta(c) for c in t.columns[:30]) + \
                (f" and {len(t.columns) - 30} more" if len(t.columns) > 30 else "")
            lines.append(f"Saved table {_meta(t.name)}: {t.n_rows:,} rows ({t.rows_with_src:,} with sources); "
                         f"columns {cols}.")
            said = [_COUNT_TEXT[k].format(n=t.counts[k]) for k in _COUNT_TEXT if t.counts.get(k)]
            if said:
                lines.append(f"WARNING for {t.name}: " + "; ".join(said) + ".")
        for c in self.charts:
            lines.append(f"Chart: {_meta(c.get('type', '?'))} of {_meta(c.get('source', '?'))}"
                         + (f" ({_meta(c.get('title'))})" if c.get("title") else "") + ".")
        return m("\n".join(lines)) if mask is not None else "\n".join(lines)


_LONG_NUMBER = re.compile(r"(?<![0-9])[0-9](?:[ .\-]?[0-9]){8,}(?![0-9])")


def _meta(v) -> str:
    """A name the code chose (a table, a column, a chart title): a pivot's columns may be data values, so a long
    number in one (nine digits or more: an ID such as an SSN written without dashes) is not shown."""
    return _LONG_NUMBER.sub("[number]", str(v if v is not None else ""))


_EVENT_NAME = re.compile(r"[A-Za-z_][A-Za-z_.]{0,59}")


def _event_name(event) -> str:
    """A blocked event's name as the AI is told it: a plain audit event name, or "other" (a status line the code
    wrote itself may say anything, an ID number among it)."""
    event = str(event or "")
    return event if _EVENT_NAME.fullmatch(event) else "other"


# What save_table had to change, as told to the AI (never silent).
_COUNT_TEXT = {
    "precision": "{n:,} numbers too long or too precise for a number column were kept exactly, as text",
    "rounded": "{n:,} fractions were stored as the nearest decimal number",
    "non_finite": "{n:,} values were not finite numbers (NaN or infinity) and were kept as text",
    "as_json": "{n:,} lists or dicts were kept as JSON text",
    "as_text": "{n:,} values of other kinds were kept as their text",
    "values_cut": "{n:,} values past the last column were not kept",
    "cells_dropped": "{n:,} cell evidence entries named no column of the table and were not kept",
    "bad_cells": "{n:,} cell evidence entries were malformed and were not kept",
}


def _remove_tree(path: Path) -> None:
    """Remove a run's folder even when the code took its own permissions away (chmod is allowed inside it)."""
    def again(_func, p, _exc):
        for x in (p, os.path.dirname(p)):
            try:
                os.chmod(x, 0o700)
            except OSError:
                pass
    for _ in range(2):
        shutil.rmtree(path, onexc=again) if sys.version_info >= (3, 12) else \
            shutil.rmtree(path, onerror=lambda f, p, e: again(f, p, e))
        if not os.path.exists(path):
            return
        for d, dirs, _files in os.walk(path):
            for x in dirs:
                try:
                    os.chmod(os.path.join(d, x), 0o700)
                except OSError:
                    pass
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def _limit_text(name: str, lim: Limits) -> str:
    return {"time": f"time ({lim.seconds:g} s)", "cpu": f"CPU time ({lim.cpu_seconds or lim.seconds:g} s)",
            "memory": f"memory ({lim.memory_mb:,} MB)",
            "output": f"output ({lim.output_chars:,} characters per stream; the rest was dropped)",
            "file_size": f"file size ({lim.file_mb:,} MB per file)", "folder": f"folder ({lim.folder_mb:,} MB)",
            "files": f"files ({lim.max_files:,} new files)", "threads": f"threads ({lim.threads})",
            "recursion": "recursion depth", "tables": f"tables ({lim.max_tables} per run)",
            "charts": f"charts ({lim.max_charts} per run)", "stopped": "stopped by the user"}.get(name, name)


def _head_tail(text: str, room: int) -> str:
    if len(text) <= room:
        return text
    head = int(room * 0.75)
    tail = room - head
    return f"{text[:head]}\n[... {len(text) - head - tail:,} characters not shown ...]\n{text[-tail:]}"


# ------------------------------------------------------------------------------------------------ child memory


class _Memory:
    """The child's real memory, read from the kernel (macOS: phys_footprint, which counts compressed pages too;
    Linux: resident set; Windows: private bytes). None when it cannot be read."""

    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.read = self._pick()

    def _pick(self):
        if sys.platform == "darwin":
            return self._mac()
        if sys.platform.startswith("linux"):
            page = os.sysconf("SC_PAGE_SIZE")
            path = f"/proc/{self.proc.pid}/statm"

            def linux() -> int | None:
                try:
                    with open(path, "rb") as f:
                        return int(f.read().split()[1]) * page
                except (OSError, ValueError, IndexError):
                    return None
            return linux
        if os.name == "nt":
            return self._windows()
        return lambda: None

    def _mac(self):
        try:
            import ctypes
            lib = ctypes.CDLL("/usr/lib/libproc.dylib")

            class RusageV0(ctypes.Structure):
                _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
                    "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size",
                    "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime")]
            fn = lib.proc_pid_rusage
            fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            fn.restype = ctypes.c_int
            buf = RusageV0()
            pid = self.proc.pid

            def mac() -> int | None:
                if fn(pid, 0, ctypes.byref(buf)) != 0:
                    return None
                return int(max(buf.phys_footprint, buf.resident_size))
            return mac
        except (OSError, AttributeError):
            return lambda: None

    def _windows(self):     # not exercised by the test suite (no Windows machine): see ask-progress.md
        try:
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                   "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                   "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
            fn = ctypes.windll.psapi.GetProcessMemoryInfo
            handle = int(self.proc._handle)       # noqa: SLF001 (Popen keeps the process handle here)

            def win() -> int | None:
                c = Counters()
                c.cb = ctypes.sizeof(c)
                if not fn(wintypes.HANDLE(handle), ctypes.byref(c), c.cb):
                    return None
                return int(max(c.PagefileUsage, c.WorkingSetSize))
            return win
        except (OSError, AttributeError, ImportError):
            return lambda: None


class _Capture:
    """Reads one of the child's pipes on a thread, keeping up to `keep` bytes and counting the rest."""

    def __init__(self, stream, keep: int):
        self.keep = keep
        self.data = bytearray()
        self.total = 0
        self._t = threading.Thread(target=self._run, args=(stream,), name="pstv-sandbox-read", daemon=True)
        self._t.start()

    def _run(self, stream) -> None:
        try:
            while True:
                chunk = stream.read1(65_536) if hasattr(stream, "read1") else stream.read(65_536)
                if not chunk:
                    break
                self.total += len(chunk)
                room = self.keep - len(self.data)
                if room > 0:
                    self.data += chunk[:room]
        except (OSError, ValueError):
            pass

    def join(self, timeout: float = 5.0) -> None:
        self._t.join(timeout)

    @property
    def cut(self) -> bool:
        return self.total > len(self.data)

    def text(self) -> str:
        return self.data.decode("utf-8", "replace")


# ------------------------------------------------------------------------------------------------ running


def _child_env(work: Path) -> dict[str, str]:
    """A fresh environment: nothing from ours (no keys, no PSTV_* settings, no proxies), only where temporary files
    go and a fixed time zone."""
    tmp = str(work / "tmp")
    env = {"HOME": str(work), "TMPDIR": tmp, "TEMP": tmp, "TMP": tmp, "SQLITE_TMPDIR": tmp, "TZ": "UTC",
           "PYTHONIOENCODING": "utf-8"}
    if os.name == "nt":
        for k in ("SYSTEMROOT", "WINDIR"):      # Windows cannot start Python without these
            if os.environ.get(k):
                env[k] = os.environ[k]
    return env


def _write_inputs(work: Path, inputs: Sequence[InputTable]) -> tuple[list[dict], int, list[str]]:
    """Each input as a JSON-lines file in the folder. Column names go in as a result set stores them
    (workspace.unique_columns): a column named _src, _cells or _row would be overwritten inside by the row's own
    sources or cell evidence, so it is renamed (said in the notes); a workspace result set already has such names."""
    from .workspace import unique_columns, value_hash
    metas, total, names, notes = [], 0, set(), []
    for k, t in enumerate(inputs, 1):
        name = str(t.name)
        if not name or name in names:
            raise ValueError(f"input table names must be unique and not empty ({name[:60]!r})")
        names.add(name)
        given = [str(c) for c in t.columns]
        cols = unique_columns(given)
        renamed = [(a, b) for a, b in zip(given, cols) if a != b]
        if renamed:
            notes.append(f"Input {name[:60]}: column(s) renamed inside the sandbox: "
                         + ", ".join(f"{a[:40]!r} is {b[:40]!r}" for a, b in renamed[:6])
                         + (f" and {len(renamed) - 6} more" if len(renamed) > 6 else "") + ".")
        where = {c: i for i, c in enumerate(given)}
        new_name = dict(zip(given, cols))
        fname = f"i{k}.jsonl"
        n = 0
        with open(work / "in" / fname, "w", encoding="utf-8") as f:
            for row in t.rows:
                if hasattr(row, "values") and hasattr(row, "src"):
                    vals, src, cells = list(row.values), list(row.src or []), getattr(row, "cells", None)
                else:
                    vals, src, *more = row
                    vals, src, cells = list(vals), list(src or []), (more[0] if more else None)
                line = [[_enc(v) for v in vals], src]
                if isinstance(cells, dict) and cells:
                    # each entry carries the fingerprint of the value it is about, so the parent can tell later
                    # whether the code changed that value before saving it back (then the evidence is not kept)
                    line.append({new_name[c]: {**e, "h": value_hash(vals[where[c]])} for c, e in cells.items()
                                 if c in where and where[c] < len(vals) and isinstance(e, dict)})
                f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
                n += 1
        total += (work / "in" / fname).stat().st_size
        metas.append({"name": name, "title": str(t.title or ""), "columns": cols, "file": fname, "n_rows": n})
    return metas, total, notes


def _enc(v: Any) -> Any:
    if isinstance(v, (bytes, bytearray, memoryview)):
        import base64
        return {"$bytes": base64.b64encode(bytes(v)).decode("ascii")}
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def _folder_bytes(work: Path, skip: Path, cap_entries: int) -> tuple[int, int]:
    """(bytes, entries) the code has written in its folder (the inputs folder is not counted)."""
    total = entries = 0
    stack = [str(work)]
    while stack and entries <= cap_entries:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    entries += 1
                    if e.path == str(skip):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total, entries


def _kill(proc: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _refused(why: str, limits: Limits, layer: str = "none") -> Result:
    return Result(ok=False, error=why, error_type="SandboxRefused", os_layer=layer, limits=limits)


def run(code: str, inputs: Sequence[InputTable] = (), limits: Limits | None = None, *,
        work_root: Path | str | None = None, tz_min: int = 0, strict: bool | None = None,
        should_stop: Callable[[], bool] | None = None, _debug: dict | None = None) -> Result:
    """Run `code` once over `inputs` and return what it did (never raises for the code's faults). work_root: where
    the run's folder is made (default: the system's temporary folder); the folder is removed by Result.close().
    strict (default config.sandbox_strict(): on for the website): refuse to run without an OS layer that isolates files. When the OS
    layer cannot start Python at all (a platform that refuses the profile), a run that is not strict is tried once
    more without it, and the result says so (os_layer "none" and a note). _debug is for the test suite only
    ({"hook": False} or {"os_layer": "off"} to check one layer on its own, {"launcher": True} to go through the
    Linux launcher on any system); never pass it from the app."""
    lim = (limits or Limits()).clamped()
    strict = config.sandbox_strict() if strict is None else bool(strict)
    if not isinstance(code, str):
        return _refused("The code must be text.", lim)
    if len(code) > MAX_CODE_CHARS:
        return _refused(f"The code is longer than {MAX_CODE_CHARS:,} characters.", lim)
    if getattr(sys, "frozen", False) or not sys.executable:
        return _refused("Python code cannot run here: this app has no separate Python interpreter.", lim)
    why = _platform_unready()
    if why:
        return _refused(why, lim)
    if strict and not sandboxos.file_isolated(sandboxos.expected()):
        return _refused("Python code is switched off here: strict sandbox mode needs an OS sandbox that isolates "
                        "files, and this system has none.", lim)
    debug = dict(_debug or {})
    root = Path(work_root) if work_root else Path(tempfile.gettempdir())
    root.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="pstv-py-", dir=str(root)))
    work = run_dir / "work"
    try:
        for sub in ("in", "out", "tmp"):
            (work / sub).mkdir(parents=True)
        (work / "out" / "result.json").touch()      # made here: it never counts against the code's new files
        metas, input_bytes, input_notes = _write_inputs(work, inputs)
    except (OSError, ValueError, TypeError) as exc:
        _remove_tree(run_dir)
        return _refused(f"The inputs could not be prepared: {exc}", lim)
    job = {"code": code, "work": str(work), "inputs": metas, "tz_min": int(tz_min),
           "cpu_seconds": lim.cpu_seconds, "file_bytes": lim.file_mb * 1024 * 1024,
           "memory_bytes": lim.memory_mb * 1024 * 1024, "open_files": lim.open_files, "threads": lim.threads,
           "max_files": lim.max_files, "output_chars": lim.output_chars, "max_tables": lim.max_tables,
           "max_charts": lim.max_charts, "strict": strict, "hook": debug.get("hook", True) is not False}
    os_layer = "off" if debug.get("os_layer") == "off" else "on"
    res = Result(ok=False, limits=lim, work_dir=work, _run_dir=run_dir)
    try:
        _supervise(res, job, lim, work, input_bytes, should_stop, os_layer, debug)
        # a shared server never runs the code without the OS layer (strict): the run fails and says why (a person's own
        # computer may, with the Python layer alone, as before)
        if res.error_type == "LaunchFailed" and os_layer == "on" and not strict and config.MODE != "server":
            why = res.error or ""
            log.warning("sandbox: the OS layer could not start Python; running without it")
            res = Result(ok=False, limits=lim, work_dir=work, _run_dir=run_dir)
            _supervise(res, job, lim, work, input_bytes, should_stop, "off", debug)
            res.notes = ([f"The OS sandbox could not start Python here, so this run had none: {why}"[:300]]
                         + res.notes)[:5]
        if input_notes:
            res.notes = (input_notes + res.notes)[:8]
    except Exception as exc:                  # our own failure, not the code's: say so, never raise into the agent
        log.warning("sandbox run failed to start or finish: %s", type(exc).__name__)
        res.ok, res.error, res.error_type = False, f"The sandbox could not run the code ({type(exc).__name__}).", \
            "SandboxError"
    if config.MODE == "server" and not sandboxos.file_isolated(res.os_layer):
        log.warning("sandbox: the OS layer here is %s, so Python the AI writes %s", res.os_layer, "is not run" if strict else "has the Python layer only")
    log.info("sandbox run: %.2f s, layer %s, tables %d, rows %d, charts %d, blocked %d, limits %s",
             res.seconds, res.os_layer, len(res.tables), sum(t.n_rows for t in res.tables), len(res.charts),
             res.n_blocked, ",".join(res.limits_hit) or "-")
    return res


def _command(work: Path, launch: dict, os_layer: str, debug: dict) -> list[str]:
    """The child's command line. macOS: sandbox-exec with this run's profile, then the interpreter on the runner.
    Linux: the interpreter on the launcher, which applies the layer and execs the interpreter on the runner. With
    the layer off (tests), the interpreter on the runner. launch (the runner's arguments) gets the layer the parent
    applied."""
    exe = sandboxos.interpreter()
    pkg_dir = str(Path(__file__).resolve().parent)
    launch.update({"os_layer": os_layer, "layer": sandboxos.LAYER_NONE, "notes": []})
    via_launcher = (os_layer == "on" and sys.platform.startswith("linux")) or bool(debug.get("launcher"))
    macos = os_layer == "on" and sys.platform == "darwin"
    if macos and sandboxos.macos_available():
        launch["layer"] = sandboxos.LAYER_MACOS
    elif macos:
        launch["notes"] = [f"{sandboxos.SANDBOX_EXEC} is missing, so there is no macOS sandbox"]
    argv = [*sandboxos.CHILD_FLAGS, "-c", sandboxos.LAUNCH_BOOT if via_launcher else sandboxos.RUN_BOOT, pkg_dir,
            json.dumps(launch)]
    if launch["layer"] == sandboxos.LAYER_MACOS:
        return sandboxos.macos_command(str(work), sandboxos.profile_roots(pkg_dir), sandboxos.device_files(), exe,
                                       argv)
    return [exe, *argv]


class _Status:
    """The child's status messages, read from a pipe as they arrive. Only what came before the code started is
    believed about the OS layer (the first layer line, a refusal); after that only blocks, limits and the end line
    count. Kept as counts and a few details, so a flood of lines costs nothing and cannot push out the real ones."""

    MAX_LINE = 64 * 1024
    MAX_PARSE = 4096                 # every real line is under 512 bytes: longer ones are the code's, never parsed

    def __init__(self, fd: int, nonce: str = ""):
        self.fd = fd
        self.nonce = nonce
        self.layer: str | None = None
        self.notes: list[str] = []
        self.refused: str | None = None
        self.launch_failed: str | None = None
        self.start: float | None = None
        self.n_blocked = 0
        self.blocked: list[dict] = []
        self.limits: list[str] = []
        self.end: str | None = None
        self.end_counts: dict = {}           # the hook's own tally, from the end line
        self.lines = 0
        self._t = threading.Thread(target=self._run, name="pstv-sandbox-status", daemon=True)
        self._t.start()

    def _run(self) -> None:
        buf = b""
        try:
            while True:
                chunk = os.read(self.fd, 65_536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self._take(line)
                if len(buf) > self.MAX_LINE:
                    buf = b""                      # a line far longer than any real one: not ours
        except OSError:
            pass
        finally:
            if buf:
                self._take(buf)
            try:
                os.close(self.fd)
            except OSError:
                pass

    def _take(self, line: bytes) -> None:
        line = line.strip()
        if not line or len(line) > self.MAX_LINE:
            return
        self.lines += 1
        if len(line) > self.MAX_PARSE or not line.startswith(b"{"):
            return
        try:
            obj = json.loads(line)
        except Exception:                    # noqa: BLE001 (the code writes here too: deep nesting, junk, anything)
            return
        if not isinstance(obj, dict):
            return
        if "blocked" in obj and "end" not in obj:
            self.n_blocked += 1
            if len(self.blocked) < 100:
                self.blocked.append({"event": str(obj["blocked"])[:80], "detail": str(obj.get("detail", ""))[:200]})
        if self.start is None:
            if "layer" in obj and self.layer is None:
                self.layer = str(obj["layer"])[:60]
                self.notes = [str(n)[:300] for n in (obj.get("notes") or [])][:5]
            if "refused" in obj and self.refused is None:
                self.refused = str(obj["refused"])[:300]
            if "launch_failed" in obj and self.launch_failed is None:
                self.launch_failed = str(obj["launch_failed"])[:300]
            if "start" in obj:
                try:
                    self.start = float(obj["start"])
                except (TypeError, ValueError):
                    self.start = 0.0
            return
        if obj.get("limit") in LIMIT_NAMES:
            self.limits.append(obj["limit"])
        if self.end is None and self.nonce and obj.get("end") == self.nonce:
            self.end = self.nonce
            tally = obj.get("tally") if isinstance(obj.get("tally"), dict) else {}
            got = {}
            for k in ("blocked", "lines", "lost"):
                v = tally.get(k)
                got[k] = v if type(v) is int and v >= 0 else 0
            got["limits"] = [x for x in tally["limits"] if x in LIMIT_NAMES] \
                if isinstance(tally.get("limits"), list) else []
            self.end_counts = got

    def join(self, timeout: float = 5.0) -> None:
        self._t.join(timeout)


def _supervise(res: Result, job: dict, lim: Limits, work: Path, input_bytes: int,
               should_stop: Callable[[], bool] | None, os_layer: str, debug: dict) -> None:
    nonce = secrets.token_hex(16)
    r_fd, w_fd = os.pipe()
    launch = {"status_fd": w_fd, "work": str(work), "strict": bool(job.get("strict"))}
    cmd = _command(work, launch, os_layer, debug)
    kwargs: dict = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                    "cwd": str(work), "env": _child_env(work), "close_fds": True, "pass_fds": (w_fd,)}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | \
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kwargs.pop("pass_fds")              # Windows: no inherited descriptors; the child reports nothing
    t_spawn = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except BaseException:
        os.close(r_fd)
        raise
    finally:
        os.close(w_fd)                      # only the child holds the writing end: its exit ends the reader
    status = _Status(r_fd, nonce)
    keep = lim.output_chars * 4 + 65_536
    out, err = _Capture(proc.stdout, keep), _Capture(proc.stderr, keep)
    try:
        proc.stdin.write(json.dumps({**job, "nonce": nonce}, ensure_ascii=False).encode("utf-8"))
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    memory = _Memory(proc)
    hit: list[str] = []
    peak = 0
    next_folder = t_spawn + FOLDER_EVERY
    rusage = None
    status_code = None
    killed = False
    deadline = t_spawn + lim.seconds
    mem_cap = lim.memory_mb * 1024 * 1024
    while True:
        if os.name == "posix":
            try:
                pid, wstatus, ru = os.wait4(proc.pid, os.WNOHANG)
            except ChildProcessError:            # reaped elsewhere (a waitpid(-1) in this process): it has ended
                status_code = proc.returncode = -1
                break
            if pid:
                rusage, status_code = ru, os.waitstatus_to_exitcode(wstatus)
                proc.returncode = status_code
                break
        elif proc.poll() is not None:
            status_code = proc.returncode
            break
        now = time.monotonic()
        why = None
        if now >= deadline:
            why = "time"
        else:
            m = memory.read()
            if m:
                peak = max(peak, m)
                if m > mem_cap:
                    why = "memory"
            if why is None and (out.total > keep * 4 or err.total > keep * 4):
                why = "output"               # writing straight to the descriptors past every cap
            if why is None and now >= next_folder:
                next_folder = now + FOLDER_EVERY
                size, entries = _folder_bytes(work, work / "in", lim.max_files + 50)
                if size > lim.folder_mb * 1024 * 1024:
                    why = "folder"
                elif entries > lim.max_files + 50:
                    why = "files"
            if why is None and should_stop is not None:
                try:
                    if should_stop():
                        why = "stopped"
                except Exception:
                    pass
        if why:
            hit.append(why)
            killed = True
            _kill(proc)
            if os.name == "posix":
                try:
                    _, wstatus, rusage = os.wait4(proc.pid, 0)
                    status_code = os.waitstatus_to_exitcode(wstatus)
                except ChildProcessError:
                    status_code = -signal.SIGKILL
                proc.returncode = status_code
            else:
                try:
                    status_code = proc.wait(10)
                except subprocess.TimeoutExpired:
                    status_code = None
            break
        time.sleep(POLL)
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)    # nothing of the group may outlive the run
        except (ProcessLookupError, PermissionError, OSError):
            pass
    out.join()
    err.join()
    status.join()
    res.seconds = round(time.monotonic() - t_spawn, 4)
    res.exit_code = status_code
    res.peak_memory_mb = round(peak / 1024 / 1024, 1) if peak else None
    if rusage is not None:
        res.cpu_seconds = round(rusage.ru_utime + rusage.ru_stime, 4)
        if not killed and status_code is not None and status_code < 0 and \
                -status_code in (getattr(signal, "SIGXCPU", -1), signal.SIGKILL) and \
                res.cpu_seconds >= (lim.cpu_seconds or lim.seconds) - 0.25:
            hit.append("cpu")
    res.stdout, res.stdout_cut = out.text(), out.cut
    res.stderr, res.stderr_cut = err.text(), err.cut
    _read_status(res, status, t_spawn)
    hit += res.limits_hit
    if status.refused:
        res.ok, res.error, res.error_type = False, "Python code is switched off here: " + status.refused + ".", \
            "SandboxRefused"
    elif os.name == "posix" and status.start is None and not killed and status_code != 0 \
            and (status.launch_failed or not status.lines):
        # the child never reached the code and said nothing: the OS layer (or the launcher's exec) kept Python from
        # starting at all
        res.ok, res.error_type = False, "LaunchFailed"
        res.error = (f"The OS sandbox could not start Python ({status.launch_failed})" if status.launch_failed
                     else f"Python did not start under the OS sandbox (exit status {status_code})")
    else:
        _read_result(res, work, hit, killed, status_code)
        if res.error_type != "ProcessEnded" and not killed and status_code == 0:
            _check_tally(res, status, nonce, hit)
    _status_limits(res, status, nonce, hit)
    res.limits_hit = [x for x in LIMIT_NAMES if x in set(hit)]
    if res.stdout_cut or res.stderr_cut:
        res.limits_hit = sorted(set(res.limits_hit) | {"output"}, key=LIMIT_NAMES.index)


def _check_tally(res: Result, status: _Status, nonce: str, hit: list[str]) -> None:
    """The run finished: its end line (with the nonce) must have come, and the hook's own tally in it must match
    what arrived. The hook's count of blocked attempts is the one reported (it goes on past the lines it sends);
    fewer block lines than the hook says it wrote whole, or lines it could not write, mean the code kept them from
    arriving (a full or non-blocking pipe), and the run is not trusted."""
    if status.end != nonce:
        _status_lost(res)
        return
    tally = status.end_counts
    res.n_blocked = max(res.n_blocked, tally.get("blocked", 0))
    hit += tally.get("limits", [])
    if tally.get("lost", 0) or status.n_blocked < tally.get("lines", 0):
        _status_lost(res, "some of the hook's reports were kept from arriving")


def _status_limits(res: Result, status: _Status, nonce: str, hit: list[str]) -> None:
    """Limit lines that came over the status pipe. A run that sent its valid end line has its limits in that line's
    tally (the hook's own record), so its lines are not believed: the code can write {"limit": ...} lines itself.
    A run that ended before its end line has only the lines: they are kept, and said to be unconfirmed."""
    if status.end is not None and status.end == nonce:
        return
    extra = [x for x in dict.fromkeys(status.limits) if x in LIMIT_NAMES and x not in hit]
    if extra:
        hit += extra
        res.notes = (res.notes + ["The run ended before its final report, so these limits are as the run reported "
                                  "them and are not confirmed: " + ", ".join(extra)])[:8]


def _status_lost(res: Result, detail: str = "closed or replaced by the code") -> None:
    """The code finished, but its end line never came (it closed or replaced the status pipe), or reports the hook
    sent did not arrive: blocks after that point are unknown. That is itself an attempt to hide something, and the
    run is not trusted."""
    res.status_lost = True
    res.ok = False
    res.n_blocked += 1
    res.blocked.append({"event": "status channel", "detail": detail})
    res.error = ((res.error + "\n") if res.error else "") + \
        "The code closed or replaced the sandbox's status channel, so this run is not trusted."
    res.error_type = res.error_type or "StatusLost"


def _read_status(res: Result, status: _Status, t_spawn: float) -> None:
    """What the child reported: its OS layer (only from before the code started), when the code started, and each
    blocked attempt and limit."""
    res.os_layer = status.layer or sandboxos.LAYER_NONE
    res.notes = list(status.notes)
    if status.start is not None:
        res.startup_seconds = round(status.start - t_spawn, 4)
    # limit lines come over a pipe the code can write to once it runs: they are taken only for a run that never
    # sent its end line (see _status_limits); a finished run's limits are the hook's own tally and the parent's
    res.n_blocked += status.n_blocked
    res.blocked += status.blocked[:100]
    if res.os_layer != sandboxos.LAYER_NONE and not sandboxos.file_isolated(res.os_layer):
        res.notes = (res.notes + ["This OS layer does not isolate files: the Python layer alone keeps files outside "
                                  "the folder out of reach."])[:6]
    res.layers = ["process", "clean environment", "fresh folder", "resource limits", "memory watch",
                  "audit hook"] + ([res.os_layer] if res.os_layer != "none" else [])


def _read_result(res: Result, work: Path, hit: list[str], killed: bool, status_code: int | None) -> None:
    path = work / "out" / "result.json"
    data = None
    try:
        if path.is_file() and path.stat().st_size <= MAX_RESULT_FILE:
            data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        if killed:
            res.error = {"time": "The code ran past its time limit and was stopped.",
                         "memory": "The code used more memory than it may and was stopped.",
                         "output": "The code wrote far more output than it may and was stopped.",
                         "folder": "The code wrote more data to its folder than it may and was stopped.",
                         "files": "The code made more files than it may and was stopped.",
                         "stopped": "The run was stopped."}.get(hit[-1] if hit else "", "The code was stopped.")
            res.error_type = "LimitReached"
        elif "cpu" in hit:
            res.error, res.error_type = "The code used more CPU time than it may and was stopped.", "LimitReached"
        else:
            res.error = f"The code ended the Python process before it finished (exit status {status_code})."
            res.error_type = "ProcessEnded"
        res.ok = False
        return
    err = data.get("error")
    res.error = str(err)[:MAX_ERROR_CHARS] if err else None
    res.error_type = str(data.get("error_type"))[:80] if data.get("error_type") else None
    for x in data.get("limits") or []:
        if x in LIMIT_NAMES:
            hit.append(x)
    lim = res.limits or Limits()
    seen_names: set[str] = set()
    for t in (data.get("tables") or [])[:lim.max_tables]:
        try:
            fname = str(t["file"])
            name = str(t["name"])[:100]
            cols = [str(c)[:MAX_COLUMN_CHARS] for c in t["columns"]][:400]
            if not _TABLE_FILE.match(fname) or not cols or not (work / "out" / fname).is_file() \
                    or name in seen_names or len(set(cols)) != len(cols):
                continue
            table = OutTable(name=name, title=str(t.get("title") or "")[:300], columns=cols, n_rows=0,
                             rows_with_src=0, path=work / "out" / fname,
                             counts={str(k)[:40]: int(v) for k, v in (t.get("counts") or {}).items()
                                     if isinstance(v, int)})
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        try:
            # counted here, from the file: the numbers the child claims are the code's to change
            table.n_rows, table.rows_with_src = _count_rows(table)
        except (OSError, ValueError):
            res.notes = (res.notes + [f"The table {name[:60]!r} the code saved could not be read back, so it "
                                      "was left out."])[:8]
            continue
        seen_names.add(name)
        res.tables.append(table)
    for c in (data.get("charts") or [])[:lim.max_charts]:
        if isinstance(c, dict) and len(json.dumps(c, default=str)) <= 20_000:
            res.charts.append(c)
    res.ok = res.error is None and not killed and status_code == 0


# ------------------------------------------------------------------------------------------------ saving


def save_results(ws, res: Result, *, code: str, inputs: Sequence[str] = (), ask: str = "") -> tuple[list, list]:
    """Save the run's tables as result sets of the chat (made_by python, with the code and its inputs; parents the
    input names) and check its charts against them. Per-cell evidence that came in with an input row is kept for a
    cell whose value the code left as it was, and left out (counted in the set's stats, cells_changed) where the
    code changed the value: the evidence was about the old value. What save_table had to convert is kept in the
    stats ("python") and said in the set's note. Returns (ResultInfo list, charts with their source renamed to the
    saved name; a chart that does not build is left out and its error is in chart["error"] of a copy)."""
    from . import charts as charts_mod
    from .workspace import value_hash
    infos, names = [], {}
    for t in res.tables:
        changed = 0
        with ws.create(t.name, t.columns, title=t.title, made_by={"tool": "python",
                                                                  "args": {"code": code, "inputs": list(inputs),
                                                                           "table": t.name}},
                       parents=list(inputs), ask=ask) as w:
            where = {c: i for i, c in enumerate(t.columns)}
            for vals, src, cells in t.records():
                if cells:
                    kept = {}
                    for col, entry in cells.items():
                        h = entry.get("h") if isinstance(entry, dict) else None
                        if h is not None and col in where and h != value_hash(vals[where[col]]):
                            changed += 1
                            continue
                        kept[col] = {k: v for k, v in entry.items() if k != "h"} if isinstance(entry, dict) \
                            else entry
                    cells = kept or None
                if not w.add(vals, src=src or None, cells=cells):
                    break
            said = [_COUNT_TEXT[k].format(n=t.counts[k]) for k in _COUNT_TEXT if t.counts.get(k)]
            if changed:
                said.append(f"{changed:,} cell evidence entries were left out because the code changed the value")
            extra = {"python": dict(t.counts)} if t.counts else {}
            if changed:
                extra["cells_changed"] = changed
            w.close(note=("Python: " + "; ".join(said) + ".") if said else "", extra_stats=extra or None)
        info = ws.info(w.name)
        infos.append(info)
        names[t.name] = info.name
    out = []
    for c in res.charts:
        spec = dict(c)
        src = spec.get("source")
        spec["source"] = names.get(src, src)
        try:
            charts_mod.build(spec, ws.source(spec["source"]))
            out.append(spec)
        except Exception as exc:
            out.append({**spec, "error": str(exc)[:300]})
    return infos, out


def _platform_unready() -> str | None:
    """Why code may not run on this system, or None. Windows is off: the child there has no status channel (no
    blocked attempt or limit would be reported), no CPU, file-size or open-file limits and no OS layer, and the
    launch path has never been run; it stays off until those exist and are tested."""
    if os.name != "posix":
        return ("Python code is not available on Windows yet: the sandbox there could not report blocked attempts "
                "or enforce its limits.")
    return None


def available() -> tuple[bool, str]:
    """(code can run here, the OS layer this platform tries). Strict mode needs a layer that isolates files (on
    Linux that is known only once a run has tried Landlock: check Result.os_layer). Off on Windows
    (_platform_unready)."""
    if getattr(sys, "frozen", False) or not sys.executable or _platform_unready():
        return False, sandboxos.LAYER_NONE
    layer = sandboxos.expected()
    if config.sandbox_strict() and not sandboxos.file_isolated(layer):
        return False, layer
    return True, layer
