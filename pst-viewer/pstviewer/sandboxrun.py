"""The child side of the Python sandbox (sandbox.py starts it): reads its job from stdin, closes itself in, and runs
the AI's code once.

The OS layer is already in force when this Python starts (sandboxos: the parent starts it under sandbox-exec on
macOS; on Linux a launcher applies seccomp and Landlock and then execs this interpreter), so ctypes is never loaded
in this process. Order matters, because each step closes a door the next one no longer needs:
1. the launch arguments (where status goes, the OS layer in force) come in argv, the job (code, limits) on stdin,
   which is then closed; the working folder is the current folder; the environment was already emptied;
2. resource limits (CPU, file size, open files, no core dumps, and on Linux address space);
3. the standard library the code is likely to use is imported now (later imports compile from source: no bytecode
   is read, see below);
4. the OS layer is checked where that is cheap and reported; in strict mode the run stops here unless it isolates
   files;
5. modules that reach outside (ctypes, sockets, subprocesses...) are dropped from sys.modules, their re-creation
   through _imp is guarded (so is a second copy of any module already loaded), and the unaudited os functions that
   make files or reach other processes are removed;
6. the audit hook: every audited event the code causes passes through it. It blocks network, processes, ctypes, the
   frame and object introspection that would reach the runner's own state, and every file access outside the
   working folder except reads of the Python installation and time zone data. The originals it guards (real sqlite3
   connections, the dump function, _imp's creators, the garbage collector's switches, signal.signal) live only in
   its closure: Python code cannot list audit hooks, so the code reaches them only by asking the hook
   (sys.audit("pstv.broker", ...)), which applies the same checks to everyone and never hands back an object that
   holds them. A frame, once held, is not audited at all (f_locals, f_back, f_globals raise no event), so every way
   to one is shut: tb_frame and the like (audited), gc.garbage with DEBUG_SAVEALL, signal handlers (called with the
   running frame), tracing; and the hook's own frames hold nothing: the checking is done in frames that are left
   before the exception is raised, from a top frame that holds only the event and the exception;
7. the code runs with helpers (table, save_table, chart, db, sql and the value parsers SQL uses), stdout and stderr
   capped, and the result is written to out/result.json.

Status goes to the parent over a pipe as JSON lines: the layer first (before the code runs, so the code cannot
change what the parent records), then every block and limit at once (so the parent sees it even if the code ends
the process), then an end line carrying a nonce that came on stdin and the hook's own tally (attempts blocked, block
lines written, lines that could not be written), so reports the code kept from arriving show as a difference. The
code gets an exception it may catch for a blocked call, but it can never make that call succeed."""

from __future__ import annotations

import builtins
import io
import json
import os
import sys
import time

MAX_JOB_BYTES = 4 * 1024 * 1024
MAX_COLUMN_CHARS = 200          # sandbox.py keeps column names up to this length
USER_FILE = "<python>"
HOOK_FILE = "<sandbox hook>"
RUNNER_FILE = os.path.basename(__file__)
STATUS_START = "start"

# Modules the code may not import (the first name, or a dotted name and everything under it). socket is not among
# them: ordinary modules import it (email.utils), and every use that reaches out (a new socket, a name lookup) is
# its own audit event, blocked below, as well as denied by the OS layer.
BLOCKED_MODULES = frozenset("""
ctypes _ctypes _ctypes_test subprocess _posixsubprocess ssl _ssl asyncio _asyncio multiprocessing
_multiprocessing _posixshmem concurrent.futures.process fcntl mmap resource termios tty pty pwd grp spwd crypt
_crypt nis syslog readline _curses curses _curses_panel _tkinter tkinter turtle dbm _dbm _gdbm shelve
urllib.request urllib.response http ftplib smtplib poplib imaplib nntplib telnetlib xmlrpc webbrowser
socketserver wsgiref venv ensurepip pip idlelib _winapi winreg msvcrt _overlapped _msi winsound _scproxy
_xxsubinterpreters _xxinterpchannels _interpreters _testcapi _testinternalcapi _testmultiphase
_testsinglephase _xxtestfuzz _testbuffer _testimportmultiple _testclinic _sqlite3 sqlite3.dbapi2
pdb bdb _lsprof cProfile profile faulthandler _tracemalloc tracemalloc sandboxos pstviewer.sandboxos
sandboxrun pstviewer.sandboxrun
""".split())

# Standard library preloaded before the doors close (imported later, a module compiles from its source).
PRELOAD = (
    "math", "cmath", "statistics", "decimal", "fractions", "numbers", "datetime", "zoneinfo", "calendar",
    "collections", "collections.abc", "itertools", "functools", "operator", "re", "json", "csv", "sqlite3",
    "sqlite3.dump",
    "difflib", "unicodedata", "textwrap", "string", "random", "heapq", "bisect", "copy", "pprint", "dataclasses",
    "enum", "typing", "array", "struct", "base64", "binascii", "hashlib", "io", "pathlib", "glob", "fnmatch",
    "shutil", "tempfile", "contextlib", "types", "weakref", "abc", "warnings", "locale", "html", "uuid",
    "secrets", "zlib", "gzip", "zipfile", "threading", "traceback", "linecache", "keyword", "codecs", "logging",
)

# Unaudited os functions that make files or reach other processes: removed (the OS layer also denies them). The
# priority, affinity and scheduling calls take any pid: the code could slow the server (a parent on the same account).
_REMOVED_OS = ("mkfifo", "mknod", "pidfd_open", "setns", "unshare", "chroot", "plock", "setpriority",
               "sched_setaffinity", "sched_setscheduler", "sched_setparam", "setpgid", "setsid", "tcsetpgrp")
_FRAME_ATTRS = frozenset(("tb_frame", "gi_frame", "cr_frame", "ag_frame", "f_back", "f_globals", "f_locals",
                          "f_builtins", "f_code", "gi_code", "cr_code", "ag_code"))
_BLOCK_PREFIXES = ("ctypes.", "socket.", "subprocess.", "_winapi.", "winreg.", "msvcrt.", "webbrowser.", "ftplib.",
                   "smtplib.", "poplib.", "imaplib.", "nntplib.", "telnetlib.", "http.client.", "urllib.",
                   "syslog.", "fcntl.", "resource.", "pdb.", "os.exec", "os.spawn", "os.posix_spawn",
                   "cpython.PyInterpreterState", "sys.monitoring", "ensurepip.")
_BLOCK_EVENTS = frozenset((
    "os.system", "os.fork", "os.forkpty", "os.kill", "os.killpg", "os.startfile", "os.add_dll_directory",
    "os.chdir", "os.link", "os.symlink", "signal.pthread_kill", "code.__new__", "marshal.load", "marshal.loads",
    "builtins.breakpoint", "gc.get_objects", "gc.get_referrers", "gc.get_referents", "sys._getframe",
    "sys._current_frames", "sys._current_exceptions", "sys.settrace", "sys.setprofile", "sys.addaudithook",
    "setopencodehook", "mmap.__new__", "sqlite3.enable_load_extension", "sqlite3.load_extension",
    "pty.spawn",
))
_ALLOWED_EVENTS = frozenset((
    "exec", "compile", "object.__setattr__", "object.__delattr__", "sys._getframemodulename", "builtins.id",
    "time.sleep", "marshal.dumps", "function.__new__", "array.__new__", "glob.glob", "glob.glob/2",
    "pickle.find_class", "builtins.input", "builtins.input/result", "sqlite3.connect/handle", "os.putenv",
    "os.unsetenv", "os.lockf", "tempfile.mkstemp", "tempfile.mkdtemp", "sys.excepthook", "sys.unraisablehook",
    "shutil.copyfile", "shutil.copymode", "shutil.copystat", "shutil.copytree", "shutil.rmtree", "shutil.move",
    "shutil.make_archive", "shutil.unpack_archive", "shutil.chown", "cpython._PySys_ClearAuditHooks",
))
_READ_EVENTS = frozenset(("os.listdir", "os.scandir", "os.fwalk", "os.getxattr", "os.listxattr"))
_WRITE_EVENTS = frozenset(("os.mkdir", "os.rmdir", "os.remove", "os.chmod", "os.chown", "os.chflags",
                           "os.lchflags", "os.utime", "os.truncate", "os.setxattr", "os.removexattr"))
_SQL_PRAGMAS = frozenset(("table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo",
                          "foreign_key_list", "foreign_key_check", "collation_list", "function_list",
                          "pragma_list", "foreign_keys", "case_sensitive_like", "recursive_triggers",
                          "integrity_check", "quick_check", "user_version", "data_version", "encoding"))
_SQL_FUNCS_DENIED = frozenset(("load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "fsdir",
                               "zipfile", "sqlar_compress", "sqlar_uncompress"))
_SQL_CONN_METHODS = frozenset(("execute", "executemany", "executescript", "cursor", "commit", "rollback", "close",
                               "create_function", "create_aggregate", "create_window_function",
                               "create_collation", "interrupt", "set_progress_handler", "set_trace_callback",
                               "iterdump", "__enter__", "__exit__"))
_SQL_CUR_METHODS = frozenset(("execute", "executemany", "executescript", "fetchone", "fetchmany", "fetchall",
                              "close", "setinputsizes", "setoutputsize"))
_SQL_CONN_ATTRS = frozenset(("row_factory", "text_factory", "isolation_level", "total_changes", "in_transaction"))
_SQL_CUR_ATTRS = frozenset(("description", "rowcount", "lastrowid", "arraysize", "row_factory"))
_SQL_SETTABLE = frozenset(("row_factory", "text_factory", "isolation_level", "arraysize"))


class SandboxBlocked(PermissionError):
    """Raised into the code for a blocked call (a PermissionError, so code that handles those keeps working)."""


def _blocked_module(name: str) -> bool:
    parts = str(name or "").split(".")
    return any(".".join(parts[:i]) in BLOCKED_MODULES for i in range(1, len(parts) + 1)) \
        or parts[-1] in BLOCKED_MODULES


def inside(real: str, root: str) -> bool:
    """real is root or beneath it (both already realpath'd and normcased)."""
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def real_path(path, cwd: str) -> str:
    """The real, normalized path a file call would reach: relative to the working folder (chdir is blocked), every
    symlink resolved."""
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    path = os.fspath(path)
    if type(path) is not str:
        # a str subclass of the code's could answer startswith() and the like as it likes: an exact copy is checked
        path = str.__str__(path) if isinstance(path, str) else os.fsdecode(bytes(path))
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    return os.path.normcase(os.path.realpath(path))


def path_allowed(path, write: bool, work: str, read_roots: list[str], read_files: frozenset) -> bool:
    """The file rule: writes only beneath the working folder; reads there or beneath a read-only root (the Python
    installation, time zone data) or of a listed file. Symlinks count where they point."""
    if isinstance(path, int):
        return True                     # an open descriptor: it came from a call that was itself checked
    try:
        real = real_path(path, work)
    except (TypeError, ValueError, OSError):
        return False
    if inside(real, work):
        return True
    if write:
        return False
    return real in read_files or any(inside(real, r) for r in read_roots)


# ------------------------------------------------------------------------------------------------ the hook


MAX_BLOCK_LINES = 500          # block lines sent to the parent per run (the count goes on: the end line carries it)

# The hook as Python sees it: a function with globals of its own (only the dispatcher), so a frame of it, should the
# code ever hold one, shows nothing but the event, its arguments and the exception. The dispatcher catches every
# exception and strips its traceback, so the frames that did the checking (which hold the guarded objects) are
# never kept alive by an exception the code receives.
_HOOK_SOURCE = (
    "def hook(event, args):\n"
    "    exc = dispatch(event, args)\n"
    "    if exc is not None:\n"
    "        raise exc\n")
_TB_ATTR = BaseException.__dict__["__traceback__"]
_CONTEXT_ATTR = BaseException.__dict__["__context__"]
_CAUSE_ATTR = BaseException.__dict__["__cause__"]
_GROUP = getattr(builtins, "BaseExceptionGroup", None)        # Python 3.11 and later


def _strip(exc: BaseException) -> BaseException:
    """The exception with no traceback, nor any on the exceptions chained to it, read through BaseException's own
    descriptors (an exception class of the code's may override the attributes; its methods must not run here)."""
    stack, seen = [exc], set()
    while stack and len(seen) < 64:
        e = stack.pop()
        if id(e) in seen or not isinstance(e, BaseException):
            continue
        seen.add(id(e))
        try:
            _TB_ATTR.__set__(e, None)
            stack.extend(x for x in (_CONTEXT_ATTR.__get__(e), _CAUSE_ATTR.__get__(e)) if x is not None)
            if _GROUP is not None and isinstance(e, _GROUP):
                stack.extend(_GROUP.__dict__["exceptions"].__get__(e))
        except Exception:
            continue
    return exc


_FUNCTION = type(_strip)
_NAMESPACE = type(sys.implementation)


class _Private:
    """Private copies, made before the code runs, of everything the hook and the status writer read while it runs.

    The code shares this process with them: it can rebind a name of this module (_FRAME_ATTRS, path_allowed ...), an
    attribute of os or os.path (realpath, normcase), or a builtin (isinstance, len, str), and a check that looked them
    up at the time of an event would then use the code's version. So each function the checks use is made again
    with globals of its own: a copy of its module's names in which builtins are a copy of the builtins, and the
    modules they reach (os, os.path, genericpath, stat, sys, the real sqlite3) are namespaces holding copies of their
    attributes (their functions made again the same way). The code never holds any of these copies: it cannot list
    audit hooks, and the hook hands nothing back that holds them."""

    def __init__(self, modules) -> None:
        self.builtins = dict(builtins.__dict__)
        self.modules = {id(m): m for m in modules if m is not None}
        self.namespaces: dict[int, object] = {}
        self.spaces: dict[int, dict] = {}
        self.functions: dict[int, object] = {}

    def value(self, v):
        if type(v) is _FUNCTION:
            return self.function(v)
        if id(v) in self.modules and self.modules[id(v)] is v:
            return self.module(v)
        return v

    def module(self, m):
        ns = self.namespaces.get(id(m))
        if ns is None:
            ns = _NAMESPACE()
            self.namespaces[id(m)] = ns
            ns.__dict__.update(self.space(m.__dict__))
        return ns

    def space(self, names: dict) -> dict:
        sp = self.spaces.get(id(names))
        if sp is None:
            sp = dict(names)
            # first: a function takes its builtins from its globals when it is made
            sp["__builtins__"] = self.builtins
            self.spaces[id(names)] = sp
            for k, v in list(sp.items()):
                if k != "__builtins__":
                    sp[k] = self.value(v)
        return sp

    def function(self, f):
        got = self.functions.get(id(f))
        if got is None:
            # (the copy's builtins come from its globals, which already hold the copy of the builtins)
            got = _FUNCTION(f.__code__, self.space(f.__globals__), f.__name__, f.__defaults__, f.__closure__)
            got.__kwdefaults__ = f.__kwdefaults__
            self.functions[id(f)] = got
        return got


def _private_copies(real_sqlite) -> _Private:
    """The copies the hook and the status writer use (see _Private): this module's names, os, os.path, genericpath,
    stat, sys and the real sqlite3, with json replaced by _status_dumps for the status lines."""
    import genericpath
    import stat
    priv = _Private((os, os.path, genericpath, stat, sys, real_sqlite))
    space = priv.space(globals())
    space["json"] = _NAMESPACE(dumps=space["_status_dumps"])
    return priv


def _status_dumps(obj, ensure_ascii: bool = True) -> str:
    """JSON for a status line, made here (json's module and classes are the code's to change): dicts, lists, str,
    int, float, bool and None, ASCII only."""
    t = type(obj)
    if obj is None:
        return "null"
    if obj is True:
        return "true"
    if obj is False:
        return "false"
    if t is int:
        return int.__repr__(obj)
    if t is float:
        return float.__repr__(obj) if obj == obj and obj not in (float("inf"), float("-inf")) else "null"
    if t is dict:
        return "{" + ", ".join(_status_dumps(str.__str__(k) if isinstance(k, str) else repr(k)) + ": "
                               + _status_dumps(v) for k, v in obj.items()) + "}"
    if t in (list, tuple):
        return "[" + ", ".join(_status_dumps(v) for v in obj) + "]"
    text = str.__str__(obj) if isinstance(obj, str) else "?"
    out = ['"']
    for ch in text:
        o = ord(ch)
        if ch == '"' or ch == "\\":
            out.append("\\" + ch)
        elif 0x20 <= o < 0x7F:
            out.append(ch)
        elif o > 0xFFFF:
            o -= 0x10000
            out.append("\\u%04x\\u%04x" % (0xD800 + (o >> 10), 0xDC00 + (o & 0x3FF)))
        else:
            out.append("\\u%04x" % o)
    out.append('"')
    return "".join(out)


def _install_hook(job: dict, work: str, read_roots: list[str], read_files: frozenset, status, real_sqlite,
                  orig: dict):
    """Install the audit hook. Everything it guards is passed in and kept only in this closure. Returns counts(),
    the hook's own tally (blocked attempts, block lines sent, limits said) for the end line."""
    import _thread

    # this function runs as a private copy (see _Private): os, sys and the helpers below are copies made before the
    # code started, so nothing the code rebinds (os.path.realpath, builtins.isinstance, this module's names) reaches
    # the checks
    _osp = os.path
    get_ident = _thread.get_ident
    # a module spec made here is a SimpleNamespace (a type whose attributes cannot be changed), never
    # importlib's ModuleSpec class, whose methods the code could replace
    spec_type = type(sys.implementation)
    is_linux = sys.platform.startswith("linux")
    from types import CodeType as code_type
    from types import TracebackType as tb_type
    max_threads = int(job.get("threads", 8))
    max_files = int(job.get("max_files", 2_000))
    state = {"threads": 0, "files": 0, "frames_for": None, "sql_connecting": None, "fd_for": None, "blocked": 0,
             "lines": 0}
    conns: dict[int, object] = {}
    curs: dict[int, object] = {}
    cur_ids: dict[int, int] = {}
    adapters: dict[int, tuple] = {}         # id(adapter) -> (adapter, the code's row factory)
    texts: dict[int, object] = {}           # id(real object) -> the code's own text_factory
    seq = [0]
    said: set[str] = set()
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    loaded_names: frozenset = orig["loaded_names"]
    loaded_ids: frozenset = orig["loaded_ids"]
    gc_lock = _thread.allocate_lock()
    gc_enable, gc_disable, gc_isenabled = orig["gc.enable"], orig["gc.disable"], orig["gc.isenabled"]
    gc_set_debug, gc_saveall = orig["gc.set_debug"], orig["gc.DEBUG_SAVEALL"]
    real_signal, default_int_handler = orig["signal.signal"], orig["signal.default_int_handler"]

    def quiet_start() -> bool:
        """Start a step during which nothing of the code's may run in this thread (frames are open to it, or a real
        connection is being made): the garbage collector is off, because it would run the code's finalizers here,
        and the lock keeps the code's own gc.enable() (which goes through the broker) from turning it on meanwhile."""
        gc_lock.acquire()
        was = gc_isenabled()
        gc_disable()
        return was

    def quiet_end(was: bool) -> None:
        if was:
            gc_enable()
        gc_lock.release()

    def block(event: str, detail: str, exc_type=SandboxBlocked, message: str = ""):
        state["blocked"] += 1
        if state["blocked"] <= MAX_BLOCK_LINES and status({"blocked": event, "detail": detail[:200]}):
            state["lines"] += 1
        message = message or f"Blocked by the sandbox: {event} ({detail[:120]})"
        if exc_type is SandboxBlocked:
            # made by OSError's own constructor: the code holds the class (it catches these) and may have given it
            # an __init__ or __new__ of its own, which must not run in here
            exc = PermissionError.__new__(SandboxBlocked, message)
            PermissionError.__init__(exc, message)
            raise exc
        raise exc_type(message)

    def limit(name: str) -> None:
        """A limit reached: said once, so the AI is told which one (a block alone does not say it)."""
        if name not in said:
            said.add(name)
            status({"limit": name})

    def check_path(event: str, path, write: bool) -> None:
        if not path_allowed(path, write, work, read_roots, read_files):
            block(event, f"{'write' if write else 'read'} {str(path)[:160]}")

    def fd_target(fd: int) -> str | None:
        """Where an open descriptor points (Linux: /proc/self/fd; macOS: fcntl F_GETPATH), or None."""
        try:
            if is_linux:
                return os.readlink(f"/proc/self/fd/{int(fd)}")
            fcntl_fn, op = orig.get("fcntl"), orig.get("F_GETPATH")
            if fcntl_fn is None or op is None:
                return None
            state["fd_for"] = get_ident()
            try:
                got = fcntl_fn(int(fd), op, bytes(1024))
            finally:
                state["fd_for"] = None
            return os.fsdecode(got.split(b"\0", 1)[0]) or None
        except (OSError, ValueError, TypeError, OverflowError):
            return None

    def check_fd_write(event: str, fd: int) -> None:
        """A change made through a descriptor (fchmod, futimes, fchown, ftruncate, fsetxattr): the descriptor may be
        a read-only one of a file outside the folder (the Python installation can be read), so where it points is
        looked up and must be inside the folder."""
        target = fd_target(fd)
        try:
            real = os.path.normcase(os.path.realpath(target)) if target else None
        except (OSError, ValueError):
            real = None
        if real is None or not inside(real, work):
            block(event, f"write through descriptor {int(fd)}" + (f" ({target[:120]})" if target else ""))

    def is_write_open(mode, flags) -> bool:
        if isinstance(mode, str) and any(c in mode for c in "wax+"):
            return True
        return isinstance(flags, int) and bool(flags & write_flags)

    def on_open(args) -> None:
        path, mode, flags = (list(args) + [None, None, None])[:3]
        if isinstance(path, int):
            return
        write = is_write_open(mode, flags)
        check_path("open", path, write)
        try:
            real = real_path(path, work)
        except (TypeError, ValueError, OSError):
            block("open", str(path)[:160])
        if not inside(real, work) and _osp.isdir(real):
            # a directory descriptor outside the folder would let relative dir_fd calls escape
            block("open", f"folder {str(path)[:160]}")
        if write and not _osp.exists(real):
            state["files"] += 1
            if state["files"] > max_files:
                limit("files")
                block("open", f"more than {max_files} new files")

    # -------------------------------------------------------------- sqlite3, through the hook
    # Nothing that holds the hook's state ever goes back to the code: no real connection or cursor, no function
    # made here (its __closure__ would reach them). Names and handles must be exactly str / int: a subclass could
    # pass a membership test as one name and be looked up as another, and any of the code's methods running here
    # (__eq__, __float__, __bool__ ...) must not run while a privileged step is under way.
    def denied(what: str, detail) -> int:
        state["blocked"] += 1
        if state["blocked"] <= MAX_BLOCK_LINES and status({"blocked": what, "detail": str(detail or "")[:200]}):
            state["lines"] += 1
        return real_sqlite.SQLITE_DENY

    def sql_auth(code, a, b, db, trigger):
        S = real_sqlite
        if code in (S.SQLITE_ATTACH, S.SQLITE_DETACH):     # VACUUM INTO asks for ATTACH too
            return denied("sqlite3.attach", a)
        if code == S.SQLITE_PRAGMA:
            return S.SQLITE_OK if str(a or "").lower() in _SQL_PRAGMAS else denied("sqlite3.pragma", a)
        if code == S.SQLITE_FUNCTION and str(b or "").lower() in _SQL_FUNCS_DENIED:
            return denied("sqlite3.function", b)
        return S.SQLITE_OK

    def plain_name(x) -> str:
        if type(x) is not str:
            raise TypeError("a name here is plain text")
        return x

    def plain_call(args, kwargs) -> tuple[tuple, dict]:
        if type(args) is not tuple or type(kwargs) is not dict or any(type(k) is not str for k in kwargs):
            raise TypeError("a request to the sandbox's sqlite3 is malformed")
        return args, kwargs

    def cursor_ref(cur) -> tuple:
        cid = cur_ids.get(id(cur))
        if cid is None:
            seq[0] += 1
            cid = seq[0]
            curs[cid] = cur
            cur_ids[id(cur)] = cid
        return ("cursor", cid)

    def wrap_out(value, handle: int | None = None):
        S = real_sqlite
        if isinstance(value, S.Cursor):
            return cursor_ref(value)
        if isinstance(value, S.Connection):
            for h, c in conns.items():
                if c is value:
                    return ("conn", h)
            return None
        return ("value", value)

    def row_factory_in(value, proxy_cursor):
        """A row factory the code sets: None, sqlite3.Row, or its own function, which then gets a proxy cursor
        (never the real one, whose .connection would reach the real connection). The adapter made here is kept
        with the code's own function, so reading the attribute back gives the code's function, never this one."""
        S = real_sqlite
        if value is None or value is S.Row:
            return value
        if not callable(value):
            raise TypeError("row_factory must be None, sqlite3.Row or a function")
        to_cid = cursor_ref

        def adapter(cur, row):
            return value(proxy_cursor(to_cid(cur)[1]), row)
        adapters[id(adapter)] = (adapter, value)
        return adapter

    def attr_out(obj, attr: str):
        """An attribute read back for the code: an adapter made here is answered with the code's own function; a
        real connection or cursor never goes out (wrap_out)."""
        value = getattr(obj, attr)
        known = adapters.get(id(value))
        if known is not None and known[0] is value:
            return ("value", known[1])
        if attr in ("row_factory", "text_factory") and value is not None and value is not real_sqlite.Row \
                and not any(value is t for t in (str, bytes, bytearray)):
            # a callable the code set itself (text_factory) is its own; anything else is not handed out
            if attr == "text_factory" and texts.get(id(obj)) is value:
                return ("value", value)
            return ("value", None)
        return wrap_out(value)

    def connect_kwargs(kwargs: dict) -> dict:
        """connect()'s options as plain values: the real connect() converts them while the hook lets a connection
        be made, so none of the code's own methods may run then."""
        out = {}
        for k, v in kwargs.items():
            if k == "timeout" and type(v) in (int, float):
                out[k] = float(v)
            elif k in ("detect_types", "cached_statements") and type(v) is int:
                out[k] = v
            elif k == "isolation_level" and (v is None or type(v) is str):
                out[k] = v
            elif k == "check_same_thread" and type(v) is bool:
                out[k] = v
            elif k == "autocommit" and (type(v) is bool or type(v) is int):
                out[k] = v
            elif k in ("timeout", "detect_types", "cached_statements", "isolation_level", "check_same_thread",
                       "autocommit"):
                raise TypeError(f"connect(): {k} must be a plain value")
            else:
                raise TypeError(f"connect() got an unexpected argument: {k}")
        return out

    def sql_connect(box) -> None:
        database, kwargs = box[0], box[1] if box[1] is not None else {}
        if type(kwargs) is not dict or any(type(k) is not str for k in kwargs):
            raise TypeError("connect() arguments are malformed")
        kwargs = dict(kwargs)
        if kwargs.pop("uri", False):
            block("sqlite3.connect", "a URI (use a file name in the folder or :memory:)")
        kwargs = connect_kwargs(kwargs)
        db = database if type(database) in (str, bytes) else os.fspath(database)
        if isinstance(db, bytes):
            db = os.fsdecode(db)
        db = plain_name(db) if type(db) is str else plain_name(str(db))
        if db not in (":memory:", ""):
            check_path("sqlite3.connect", db, True)
        was = quiet_start()
        state["sql_connecting"] = get_ident()
        try:
            conn = real_sqlite.connect(db, **kwargs)
        finally:
            state["sql_connecting"] = None
            quiet_end(was)
        conn.set_authorizer(sql_auth)
        conn.setlimit(real_sqlite.SQLITE_LIMIT_ATTACHED, 0)
        conn.setlimit(real_sqlite.SQLITE_LIMIT_LENGTH, 256 * 1024 * 1024)
        seq[0] += 1
        conns[seq[0]] = conn
        box.append(seq[0])

    def set_attr(obj, attr: str, value, proxy_cursor) -> None:
        if attr not in _SQL_SETTABLE:
            raise AttributeError(f"{attr} cannot be set")
        if attr == "row_factory":
            value = row_factory_in(value, proxy_cursor)
        elif attr == "text_factory" and callable(value) and not any(value is t for t in (str, bytes, bytearray)):
            texts[id(obj)] = value
        setattr(obj, attr, value)

    def sql_conn(box) -> None:
        handle, name, args, kwargs, proxy_cursor = box[:5]
        name = plain_name(name)
        args, kwargs = plain_call(args, kwargs)
        conn = conns.get(handle) if type(handle) is int else None
        if conn is None:
            raise real_sqlite.ProgrammingError("Cannot operate on a closed database.")
        if name == "get":
            attr = plain_name(args[0] if args else None)
            if attr not in _SQL_CONN_ATTRS:
                raise AttributeError(attr)
            box.append(attr_out(conn, attr))
            return
        if name == "set":
            attr, value = args
            set_attr(conn, plain_name(attr), value, proxy_cursor)
            box.append(("value", None))
            return
        if name not in _SQL_CONN_METHODS:
            raise AttributeError(f"sqlite3 connections here have no {name!r}")
        if name == "iterdump":
            # the dump function kept when the doors closed: never one the code could have put in sys.modules
            box.append(("value", list(orig["iterdump"](conn))))
            return
        out = getattr(conn, name)(*args, **kwargs)
        if name == "close":
            conns.pop(handle, None)
        box.append(wrap_out(out))

    def sql_cur(box) -> None:
        cid, name, args, kwargs, proxy_cursor = box[:5]
        name = plain_name(name)
        args, kwargs = plain_call(args, kwargs)
        cur = curs.get(cid) if type(cid) is int else None
        if cur is None:
            raise real_sqlite.ProgrammingError("Cannot operate on a closed cursor.")
        if name == "get":
            attr = plain_name(args[0] if args else None)
            if attr not in _SQL_CUR_ATTRS:
                raise AttributeError(attr)
            box.append(attr_out(cur, attr))
            return
        if name == "set":
            attr, value = args
            set_attr(cur, plain_name(attr), value, proxy_cursor)
            box.append(("value", None))
            return
        if name not in _SQL_CUR_METHODS:
            raise AttributeError(f"sqlite3 cursors here have no {name!r}")
        out = getattr(cur, name)(*args, **kwargs)
        if name == "close":
            curs.pop(cid, None)
            cur_ids.pop(id(cur), None)
        box.append(wrap_out(out))

    def sql_module(box) -> None:
        name, args = plain_name(box[0]), box[1]
        if type(args) is not tuple or name not in ("register_adapter", "register_converter", "complete_statement",
                                                   "enable_callback_tracebacks"):
            raise AttributeError(name)
        box.append(getattr(real_sqlite, name)(*args))

    # -------------------------------------------------------------- _imp's module creators
    def check_spec(spec, dynamic: bool):
        """A fresh spec made of the name and origin read ONCE and checked: the code's own spec object could answer
        a harmless name to the check and another one to the creator."""
        name = getattr(spec, "name", "")
        origin = getattr(spec, "origin", None) if dynamic else None
        if type(name) is not str or (origin is not None and type(origin) is not str):
            block("import", "a module spec with a name that is not plain text", ImportError,
                  "Blocked by the sandbox: a module spec must name the module in plain text")
        stem = os.path.basename(str(origin or "")).split(".")[0]
        if _blocked_module(name) or (stem and stem in BLOCKED_MODULES) or name.split(".")[-1] == "_imp":
            block("import", name, ImportError, f"Blocked by the sandbox: import of {name!r}")
        if name in loaded_names:
            # a fresh copy of a module loaded before the doors closed (posix, gc, _signal ...) would come with the
            # functions taken out of the loaded one; nothing needs a second copy
            block("import", f"{name} again", ImportError,
                  f"Blocked by the sandbox: {name!r} is already loaded and cannot be created again")
        if dynamic:
            if not origin or not path_allowed(origin, False, work, read_roots, frozenset()) \
                    or inside(real_path(origin, work), work):
                block("import", f"{name} from {str(origin)[:120]}", ImportError,
                      "Blocked by the sandbox: a compiled module from outside the Python installation")
        return spec_type(name=name, loader=None, origin=origin, submodule_search_locations=None, parent="",
                         has_location=False, cached=None, loader_state=None)

    def format_tb(box) -> None:
        exc = box[0]
        out = []
        tb = getattr(exc, "__traceback__", None) if isinstance(exc, BaseException) else None
        if type(tb) is not tb_type:
            box.append(out)                 # only a real traceback is walked: nothing of the code's runs in here
            return
        was = quiet_start()
        state["frames_for"] = get_ident()
        try:
            while type(tb) is tb_type and len(out) < 200:
                code = tb.tb_frame.f_code
                # only exact str and int are used: a subclass's __str__ would run the code's own method here, while
                # frames are open to this thread
                fname = code.co_filename if type(code) is code_type and type(code.co_filename) is str else "?"
                cname = code.co_name if type(code) is code_type and type(code.co_name) is str else "?"
                line = tb.tb_lineno if type(tb.tb_lineno) is int else 0
                out.append((fname, line, cname))
                tb = tb.tb_next
        finally:
            state["frames_for"] = None
            quiet_end(was)
        box.append(out)

    def exec_module(box, which: str) -> None:
        """_imp.exec_builtin / exec_dynamic: running a loaded module's set-up again would put back what was taken
        out of it (gc.garbage, for one); a module the import system has just made is run as usual."""
        mod = box[0]
        if id(mod) in loaded_ids:
            name = getattr(mod, "__name__", "?")
            block("import", f"{name if type(name) is str else '?'} run again", ImportError,
                  "Blocked by the sandbox: a module that is already loaded cannot be set up again")
        box.append(orig[which](mod))

    def gc_switch(box, on: bool) -> None:
        with gc_lock:                       # never in the middle of a step that turned the collector off
            (gc_enable if on else gc_disable)()
        box.append(None)

    def gc_debug(box) -> None:
        flags = box[0]
        if type(flags) is not int:
            raise TypeError("gc.set_debug() takes an int")
        if flags & gc_saveall:
            # DEBUG_SAVEALL keeps every unreachable object in gc.garbage: frames of finished calls among them
            block("gc.set_debug", "DEBUG_SAVEALL")
        box.append(gc_set_debug(flags))

    def set_signal(box) -> None:
        signalnum, handler = box[0], box[1]
        if not isinstance(signalnum, int):
            raise TypeError("signal number must be an int")
        signalnum = int.__index__(signalnum)       # the value itself: no method of a subclass runs here
        if not (type(handler) is int or handler is default_int_handler):
            # a handler is called with the frame that was running when the signal came, whichever it is (one of the
            # hook's, too); the default actions and ignoring a signal are allowed
            block("signal.signal", "a handler function (only SIG_DFL and SIG_IGN are allowed here)")
        box.append(real_signal(signalnum, handler))

    broker = {
        "create_builtin": lambda box: box.append(orig["create_builtin"](check_spec(box[0], False))),
        "create_dynamic": lambda box: box.append(orig["create_dynamic"](check_spec(box[0], True))),
        "exec_builtin": lambda box: exec_module(box, "exec_builtin"),
        "exec_dynamic": lambda box: exec_module(box, "exec_dynamic"),
        "gc.enable": lambda box: gc_switch(box, True), "gc.disable": lambda box: gc_switch(box, False),
        "gc.set_debug": gc_debug, "signal.signal": set_signal,
        "sql.connect": sql_connect, "sql.conn": sql_conn, "sql.cur": sql_cur, "sql.module": sql_module,
        "format_tb": format_tb,
    }

    def inner(event: str, args: tuple) -> None:
        if event == "open":
            on_open(args)
            return
        if event == "object.__getattr__":
            if len(args) > 1 and args[1] in _FRAME_ATTRS and state["frames_for"] != get_ident():
                block(event, str(args[1]), AttributeError, f"Blocked by the sandbox: .{args[1]}")
            return
        if event in _ALLOWED_EVENTS:
            return
        if event == "pstv.broker":
            op, box = (args + (None, None))[:2]
            fn = broker.get(op) if type(op) is str else None
            # exactly a list: a subclass could run the code's own methods in the middle of a request
            if fn is None or type(box) is not list:
                block(event, "a request the sandbox does not take", ValueError)
            fn(box)
            return
        if event == "pstv.blocked":                  # a removed os function was called
            block(str(args[0] if args else "?")[:60], "removed by the sandbox")
            return
        if event == "pstv.limit":                    # the capped stdout/stderr dropped output
            if args and type(args[0]) is str and args[0] == "output":
                limit("output")
            return
        if event == "import":
            name = args[0] if args else ""
            if _blocked_module(name):
                block("import", str(name), ImportError, f"Blocked by the sandbox: import of {name!r}")
            return
        if event == "_thread.start_new_thread":
            state["threads"] += 1
            if state["threads"] > max_threads:
                limit("threads")
                block(event, f"more than {max_threads} threads", RuntimeError,
                      f"Blocked by the sandbox: more than {max_threads} threads")
            return
        if event == "sqlite3.connect":
            if state["sql_connecting"] != get_ident():
                block(event, str(args[0] if args else "")[:160])
            return
        if event in _READ_EVENTS:
            path = args[0] if args else None
            if path is not None:
                check_path(event, path, False)
            return
        if event in _WRITE_EVENTS:
            if args and isinstance(args[0], int):
                check_fd_write(event, args[0])
            elif args:
                check_path(event, args[0], True)
            return
        if event == "os.rename":
            check_path(event, args[0], True)
            check_path(event, args[1], True)
            return
        if event.startswith("fcntl.") and state["fd_for"] == get_ident():
            return                                   # the hook's own look-up of where a descriptor points
        if event in _BLOCK_EVENTS or event.startswith(_BLOCK_PREFIXES):
            block(event, "; ".join(str(a)[:60] for a in args[:2]))
            return

    def dispatch(event, args):
        try:
            inner(event, args)
        except BaseException as exc:         # noqa: B036 (every exception leaves here without its frames)
            return _strip(exc)
        return None

    def counts() -> dict:
        return {"blocked": state["blocked"], "lines": state["lines"], "limits": sorted(said)}

    space = {"__builtins__": {}, "dispatch": dispatch}
    exec(compile(_HOOK_SOURCE, HOOK_FILE, "exec"), space)
    sys.addaudithook(space.pop("hook"))
    return counts


# ------------------------------------------------------------------------------------------------ sqlite3 proxy


def _sqlite_module(real):
    """A stand-in for the sqlite3 module: the same names, but connections and cursors are handles that the audit
    hook resolves. The code never holds a real connection, so it cannot remove the authorizer that keeps ATTACH,
    VACUUM INTO, extension loading and file functions out of SQL."""
    import types
    mod = types.ModuleType("sqlite3", "sqlite3 for the sandbox: in-memory databases and files in the working folder")

    def broker(op: str, box: list):
        sys.audit("pstv.broker", op, box)
        return box[-1]

    class Cursor:
        __slots__ = ("_cid", "_conn")

        def __init__(self, cid, conn=None):
            self._cid = cid
            self._conn = conn

        def _call(self, name, *args, **kwargs):
            return _unwrap(broker("sql.cur", [self._cid, name, args, kwargs, _proxy_cursor]), self._conn)

        def execute(self, sql, parameters=()):
            return self._call("execute", sql, parameters)

        def executemany(self, sql, seq_of_parameters):
            return self._call("executemany", sql, seq_of_parameters)

        def executescript(self, script):
            return self._call("executescript", script)

        def fetchone(self):
            return self._call("fetchone")

        def fetchmany(self, size=None):
            return self._call("fetchmany", *(() if size is None else (size,)))

        def fetchall(self):
            return self._call("fetchall")

        def close(self):
            return self._call("close")

        def setinputsizes(self, sizes):
            return None

        def setoutputsize(self, size, column=None):
            return None

        def __iter__(self):
            while True:
                rows = self.fetchmany(500)
                if not rows:
                    return
                yield from rows

        def __getattr__(self, attr):
            if attr in _SQL_CUR_ATTRS:
                return broker("sql.cur", [self._cid, "get", (attr,), {}, _proxy_cursor])[1]
            raise AttributeError(attr)

        def __setattr__(self, attr, value):
            if attr in Cursor.__slots__:
                object.__setattr__(self, attr, value)
            else:
                broker("sql.cur", [self._cid, "set", (attr, value), {}, _proxy_cursor])

        @property
        def connection(self):
            return self._conn

    def _proxy_cursor(cid):
        return Cursor(cid)

    class Connection:
        __slots__ = ("_h",)

        def __init__(self, database=":memory:", **kwargs):
            object.__setattr__(self, "_h", broker("sql.connect", [database, kwargs, _proxy_cursor]))

        def _call(self, name, *args, **kwargs):
            return _unwrap(broker("sql.conn", [self._h, name, args, kwargs, _proxy_cursor]), self)

        def execute(self, sql, parameters=()):
            return self._call("execute", sql, parameters)

        def executemany(self, sql, parameters):
            return self._call("executemany", sql, parameters)

        def executescript(self, script):
            return self._call("executescript", script)

        def cursor(self):
            return self._call("cursor")

        def commit(self):
            return self._call("commit")

        def rollback(self):
            return self._call("rollback")

        def close(self):
            return self._call("close")

        def interrupt(self):
            return self._call("interrupt")

        def iterdump(self):
            return iter(self._call("iterdump"))

        def create_function(self, name, narg, func, *, deterministic=False):
            return self._call("create_function", name, narg, func, deterministic=deterministic)

        def create_aggregate(self, name, n_arg, aggregate_class):
            return self._call("create_aggregate", name, n_arg, aggregate_class)

        def create_window_function(self, name, num_params, aggregate_class):
            return self._call("create_window_function", name, num_params, aggregate_class)

        def create_collation(self, name, callable_):
            return self._call("create_collation", name, callable_)

        def set_progress_handler(self, handler, n):
            return self._call("set_progress_handler", handler, n)

        def set_trace_callback(self, trace_callback):
            return self._call("set_trace_callback", trace_callback)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self._call("__exit__", *exc)

        def __getattr__(self, attr):
            if attr in _SQL_CONN_ATTRS:
                return broker("sql.conn", [self._h, "get", (attr,), {}, _proxy_cursor])[1]
            raise AttributeError(f"sqlite3 connections here have no {attr!r}")

        def __setattr__(self, attr, value):
            broker("sql.conn", [self._h, "set", (attr, value), {}, _proxy_cursor])

    def _unwrap(out, conn):
        if out is None:
            return None
        kind, value = out
        if kind == "cursor":
            return Cursor(value, conn)
        if kind == "conn":
            return conn
        return value

    def connect(database=":memory:", **kwargs):
        return Connection(database, **kwargs)

    for name in dir(real):
        if name.startswith("SQLITE_") or name.startswith("PARSE_") or name in (
                "Row", "Error", "Warning", "InterfaceError", "DatabaseError", "DataError", "OperationalError",
                "IntegrityError", "InternalError", "ProgrammingError", "NotSupportedError", "sqlite_version",
                "sqlite_version_info", "apilevel", "paramstyle", "threadsafety", "Blob", "PrepareProtocol"):
            setattr(mod, name, getattr(real, name))
    mod.Connection, mod.Cursor, mod.connect, mod.Binary = Connection, Cursor, connect, memoryview
    for name in ("register_adapter", "register_converter", "complete_statement", "enable_callback_tracebacks"):
        setattr(mod, name, (lambda n: lambda *a: broker("sql.module", [n, a]))(name))
    return mod


# ------------------------------------------------------------------------------------------------ helpers


class _Capped(io.TextIOBase):
    """stdout / stderr for the code: written straight to the pipe, up to `cap` characters; past it the rest is
    dropped (counted) and the run notes the output limit, so a huge print ends neither the run nor the parent."""

    def __init__(self, fd: int, cap: int):
        self._fd, self._cap, self.n, self.dropped = fd, max(0, int(cap)), 0, 0
        self._buf: list[str] = []
        self._size = 0
        self._last = 0.0

    @property
    def encoding(self):
        return "utf-8"

    def writable(self):
        return True

    def isatty(self):
        return False

    def write(self, s) -> int:
        if not isinstance(s, str):
            raise TypeError(f"write() argument must be str, not {type(s).__name__}")
        room = self._cap - self.n
        if room <= 0:
            self._drop(len(s))
            return len(s)
        part = s if len(s) <= room else s[:room]
        if len(part) < len(s):
            self._drop(len(s) - len(part))
        self.n += len(part)
        self._buf.append(part)
        self._size += len(part)
        now = time.monotonic()
        if self._size >= 65_536 or ("\n" in part and (self._size >= 4_096 or now - self._last >= 0.2)):
            self._last = now
            self.flush()
        return len(s)

    def _drop(self, n: int) -> None:
        if not self.dropped:
            sys.audit("pstv.limit", "output")
        self.dropped += n
        if self.dropped > 10 * max(self._cap, 10_000):
            # far past the cap: a print loop that would only run into the time limit; stop it here
            raise OSError("Stopped by the sandbox: the output limit was reached long ago")

    def flush(self) -> None:
        if not self._buf:
            return
        data = "".join(self._buf).encode("utf-8", "replace")
        self._buf, self._size = [], 0
        view = memoryview(data)
        while view:
            try:
                n = os.write(self._fd, view)
            except InterruptedError:
                continue
            except OSError:
                return
            view = view[n:]


def _count(counts: dict, key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def _plain(v, counts: dict):
    """A value as the parent stores it: JSON scalars as they are, everything else converted, and every conversion
    that is not exact counted (Result.text tells the AI): numbers too long for a 64-bit integer or too precise for
    a float are kept exactly, as text ("precision"); fractions that become the nearest float ("rounded")."""
    if v is None or isinstance(v, (str, bool)):
        return v
    if isinstance(v, int):
        if -2 ** 63 <= v < 2 ** 63:
            return int(v)
        _count(counts, "precision")
        return str(int(v))
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            _count(counts, "non_finite")
            return str(v)
        return float(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        import base64
        return {"$bytes": base64.b64encode(bytes(v)).decode("ascii")}
    import datetime as _dt
    import decimal as _dec
    import fractions as _fr
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, _dec.Decimal):
        if not v.is_finite():
            _count(counts, "non_finite")
            return str(v)
        if v == v.to_integral_value() and abs(v) < 2 ** 63:
            return int(v)
        f = float(v)
        if _dec.Decimal(repr(f)) == v:
            return f                          # the float shows the same digits (19.99 stays 19.99)
        _count(counts, "precision")
        return str(v)
    if isinstance(v, _fr.Fraction):
        f = float(v)
        if _fr.Fraction(f) != v:
            _count(counts, "rounded")
        return f
    if isinstance(v, (list, tuple, dict, set, frozenset)):
        _count(counts, "as_json")
        return json.dumps(list(v) if isinstance(v, (set, frozenset)) else v, ensure_ascii=False, default=str)
    if hasattr(v, "__float__") and hasattr(v, "__int__"):
        try:
            return float(v)
        except (TypeError, ValueError, OverflowError):
            pass
    _count(counts, "as_text")
    return str(v)


def _plain_cells(cells, columns: list[str], counts: dict) -> dict | None:
    """A row's per-cell evidence ({column: {"src", "flag", "also", "note", "h"}}) as written for the parent: only
    entries for columns of the table, as JSON. "h" is the fingerprint of the value the entry was written for (from
    the input): the parent keeps the entry only if the saved value is still that value."""
    if cells is None or cells == {}:
        return None
    if not isinstance(cells, dict):
        _count(counts, "bad_cells")
        return None
    out = {}
    cols = set(columns)
    for col, info in cells.items():
        if not isinstance(col, str) or not isinstance(info, dict):
            _count(counts, "bad_cells")
        elif col not in cols:
            _count(counts, "cells_dropped")
        else:
            try:
                out[col] = json.loads(json.dumps(info, ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                _count(counts, "bad_cells")
    return out or None


def _str_keys(r: dict) -> dict:
    """A dict row whose keys are not all text, keyed by their text (the column names), with every value kept; two
    keys with the same text (1 and "1") would make one column of two values, so that is refused."""
    out: dict = {}
    for k, v in r.items():
        key = k if type(k) is str else str(k)
        if key in out:
            raise ValueError(f"a row has two keys that are both the column {key!r} (such as 1 and '1')")
        out[key] = v
    return out


def _src_list(v) -> list[str]:
    if v is None or v == "":
        return []
    if isinstance(v, str):
        try:
            got = json.loads(v) if v.startswith("[") else [v]
        except ValueError:
            got = [v]
        v = got
    if isinstance(v, (list, tuple, set, frozenset)):
        out: list[str] = []
        for x in v:
            out.extend(_src_list(x) if isinstance(x, (list, tuple, set, frozenset)) else [str(x)])
        return out
    return [str(v)]


def _decode(v):
    if isinstance(v, dict) and "$bytes" in v:
        import base64
        try:
            return base64.b64decode(v["$bytes"])
        except (ValueError, TypeError):
            return None
    return v


class _Session:
    """The helpers' state: the input tables, what the code saved, its charts."""

    def __init__(self, work: str, job: dict):
        self.work = work
        self.inputs = {t["name"]: t for t in job.get("inputs", [])}
        self.saved: dict[str, dict] = {}
        self.order: list[str] = []
        self.charts: list[dict] = []
        self.rows_cache: dict[str, list] = {}
        self.max_tables = int(job.get("max_tables", 50))
        self.max_charts = int(job.get("max_charts", 20))
        self.db_conn = None
        self.limits: set[str] = set()

    def _need(self, name):
        if not isinstance(name, str):
            raise TypeError("a table name is text")
        if name in self.saved:
            return None
        t = self.inputs.get(name)
        if t is None:
            known = ", ".join(sorted(self.inputs) + sorted(self.saved)) or "none"
            raise KeyError(f"no table named {name!r} (tables: {known[:400]})")
        return t

    def columns(self, name) -> list[str]:
        t = self._need(name)
        return list(self.saved[name]["columns"] if t is None else t["columns"])

    def rows(self, name):
        """Every row of a table as a dict (with "_src": its sources), read as you go."""
        t = self._need(name)
        if t is None:
            yield from (dict(r) for r in self.rows_cache.get(name, []))
            return
        cols = t["columns"]
        with open(os.path.join(self.work, "in", t["file"]), "r", encoding="utf-8") as f:
            for line in f:
                vals, src, *more = json.loads(line)
                row = dict(zip(cols, (_decode(v) for v in vals)))
                row["_src"] = src or []
                if more and more[0]:
                    row["_cells"] = more[0]          # per-cell evidence and flags, where the input had them
                yield row

    def table(self, name) -> list[dict]:
        return list(self.rows(name))

    def save_table(self, name, rows, columns=None, title=None) -> str:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("save_table needs a name (text)")
        name = name.strip()[:100]
        if name in self.saved:
            raise ValueError(f"a table named {name!r} was already saved by this code; use another name")
        if name in self.inputs:
            # it would hide the input for the rest of the run (table(), db() and sql() would disagree)
            raise ValueError(f"{name!r} is the name of an input table; save the result under another name")
        if len(self.saved) >= self.max_tables:
            self.limits.add("tables")
            raise RuntimeError(f"at most {self.max_tables} tables can be saved in one run")
        if title is not None and not isinstance(title, str):
            raise TypeError("title is text")
        if isinstance(rows, dict):
            raise TypeError("rows is a list of rows (dicts or lists), not one dict")
        rows = list(rows)
        if any(type(k) is not str for r in rows if isinstance(r, dict) for k in r):
            rows = [_str_keys(r) if isinstance(r, dict) else r for r in rows]
        if columns is None:
            seen: dict[str, None] = {}
            width = 0
            for r in rows:
                if isinstance(r, dict):
                    for k in r:
                        if k not in ("_src", "_cells", "_row"):
                            seen.setdefault(str(k), None)
                else:
                    width = max(width, len(r))
            columns = list(seen) + [f"column_{i + 1}" for i in range(len(seen), width)]
        else:
            columns = [str(c) for c in columns]
        if not columns:
            raise ValueError("the table has no columns: give columns=[...] or rows with values")
        if len(columns) > 400:
            raise ValueError("a table can have at most 400 columns")
        long = next((c for c in columns if len(c) > MAX_COLUMN_CHARS), None)
        if long is not None:
            raise ValueError(f"a column name is longer than {MAX_COLUMN_CHARS} characters: {long[:60]!r}...")
        twice = next((c for i, c in enumerate(columns) if c in columns[:i]), None)
        if twice is not None:
            raise ValueError(f"two columns are both named {twice[:100]!r}")
        counts: dict[str, int] = {}
        k = len(self.order) + 1
        fname = f"t{k}.jsonl"
        kept: list[dict] = []
        n_src = 0
        try:
            with open(os.path.join(self.work, "out", fname), "w", encoding="utf-8") as f:
                for r in rows:
                    cells = None
                    if isinstance(r, dict):
                        vals = [_plain(r.get(c), counts) for c in columns]
                        src = _src_list(r.get("_src"))
                        cells = _plain_cells(r.get("_cells"), columns, counts)
                    elif isinstance(r, (list, tuple)):
                        vals = [_plain(v, counts) for v in list(r)[:len(columns)]]
                        vals += [None] * (len(columns) - len(vals))
                        src = []
                        if len(r) > len(columns):
                            counts["values_cut"] = counts.get("values_cut", 0) + len(r) - len(columns)
                    else:
                        raise TypeError(f"a row is a dict or a list, not {type(r).__name__}")
                    n_src += bool(src)
                    f.write(json.dumps([vals, src] + ([cells] if cells else []), ensure_ascii=False) + "\n")
                    row = dict(zip(columns, vals), _src=src)
                    if cells:
                        row["_cells"] = cells
                    kept.append(row)
        except OSError as exc:
            if getattr(exc, "errno", None) == 27:              # EFBIG: past the file-size limit
                self.limits.add("file_size")
                raise OSError(27, "the table is larger than the sandbox's file-size limit") from None
            raise
        self.saved[name] = {"name": name, "title": title or "", "columns": columns, "file": fname,
                            "n_rows": len(kept), "rows_with_src": n_src, "counts": counts}
        self.order.append(name)
        self.rows_cache[name] = kept
        return name

    def chart(self, spec) -> None:
        from pstviewer import charts
        if not isinstance(spec, dict):
            raise TypeError("chart(spec): spec is a dict such as {'type': 'column', 'x': 'Month', 'y': 'Revenue', "
                            "'source': 'my_table'}")
        if len(self.charts) >= self.max_charts:
            self.limits.add("charts")
            raise RuntimeError(f"at most {self.max_charts} charts in one run")
        spec = dict(spec)
        source = spec.get("source")
        if source is None:
            source = self.order[-1] if self.order else (next(iter(self.inputs)) if len(self.inputs) == 1 else None)
            if source is None:
                raise ValueError("chart needs 'source': the name of a saved or input table")
            spec["source"] = source
        cols = self.columns(source)
        data = [[r.get(c) for c in cols] for r in self.rows(source)]
        charts.build(spec, {"columns": cols, "rows": data})        # raises charts.SpecError (a ValueError)
        text = json.dumps(spec, ensure_ascii=False, default=str)
        if len(text) > 20_000:
            raise ValueError("the chart spec is too long")
        self.charts.append(json.loads(text))

    def db(self):
        """An in-memory SQLite database holding every input table (and the tables saved so far), with the same
        helper functions as the SQL tool."""
        import sqlite3                       # the sandbox's sqlite3
        from pstviewer import values
        conn = sqlite3.connect(":memory:")
        for fname, fn, n in _value_functions(values):
            conn.create_function(fname, n, fn, deterministic=True)
        for name in list(self.inputs) + list(self.order):
            cols = self.columns(name)
            q = ", ".join('"' + c.replace('"', '""') + '"' for c in cols)
            tname = '"' + name.replace('"', '""') + '"'
            conn.execute(f"CREATE TABLE {tname} ({q}, _src)")
            marks = ", ".join("?" * (len(cols) + 1))
            conn.executemany(f"INSERT INTO {tname} VALUES ({marks})",
                             ([*(r.get(c) for c in cols), json.dumps(r.get("_src") or [])]
                              for r in self.rows(name)))
        conn.commit()
        return conn

    def sql(self, query, *params) -> list[dict]:
        if self.db_conn is None:
            self.db_conn = self.db()
        cur = self.db_conn.execute(query, params)
        names = [d[0] for d in (cur.description or [])]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def _value_functions(values) -> list[tuple]:
    """The SQL tool's helper functions, by the same names (workspace.open_query_connection), so SQL and Python agree."""
    return [("num", values.to_number, 1), ("find_num", values.find_number, 1), ("percent", values.percent, 1),
            ("currency", values.currency, 1), ("per", values.per, 1), ("iso_date", values.to_date, 1), ("iso_date", values.to_date, 2),
            ("iso_datetime", values.to_datetime, 1), ("iso_month", values.to_month, 1),
            ("iso_year", values.to_year, 1), ("excel_date", values.excel_date, 1),
            ("days_between", values.days_between, 2), ("name_key", values.name_key, 1), ("norm", values.norm, 1),
            ("loose", values.loose, 1), ("email_of", values.email_of, 1), ("domain_of", values.domain_of, 1),
            ("phone_key", values.phone_key, 1), ("regexp", values.regexp, 2), ("regex_find", values.regex_find, 2),
            ("regex_count", values.regex_count, 2)]


def merge_src(*parts) -> list[str]:
    """The union of sources, in first-seen order: merge_src(rows) for a group's rows, or merge_src(a, b) for lists."""
    seen: dict[str, None] = {}
    for p in parts:
        items = p if isinstance(p, (list, tuple, set, frozenset)) else [p]
        for x in items:
            for ref in _src_list(x.get("_src") if isinstance(x, dict) else x):
                seen.setdefault(ref, None)
    return list(seen)


def _namespace(sess: _Session, tz_min: int) -> dict:
    from pstviewer import textutil, values
    ns = {"__name__": "__main__", "__builtins__": builtins, "__doc__": None,
          "table": sess.table, "rows": sess.rows, "columns": sess.columns,
          "tables": lambda: list(sess.inputs) + list(sess.order),
          "save_table": sess.save_table, "chart": sess.chart, "db": sess.db, "sql": sess.sql,
          "merge_src": merge_src, "exit": sys.exit, "quit": sys.exit,
          "email_day": lambda iso: (textutil.email_day(str(iso), tz_min) or None) if iso else None,
          "to_number": values.to_number, "to_date": values.to_date}
    for fname, fn, _n in _value_functions(values):
        ns.setdefault(fname, fn)
    ns["iso_date"] = values.to_date
    ns["regex_find"] = values.regex_find
    return ns


# ------------------------------------------------------------------------------------------------ main


def _set_limits(job: dict) -> None:
    if os.name != "posix":
        return
    import resource
    import signal

    def lim(which, soft, hard=None):
        hard = soft if hard is None else hard
        try:
            old_soft, old_hard = resource.getrlimit(which)
            if old_hard != resource.RLIM_INFINITY:
                hard = min(hard, old_hard)
                soft = min(soft, hard)
            resource.setrlimit(which, (soft, hard))
        except (ValueError, OSError):
            pass

    cpu = max(1, int(float(job.get("cpu_seconds", 30)) + 0.999))
    lim(resource.RLIMIT_CPU, cpu, cpu + 1)
    lim(resource.RLIMIT_FSIZE, int(job.get("file_bytes", 512 * 1024 * 1024)))
    lim(resource.RLIMIT_NOFILE, int(job.get("open_files", 128)))
    lim(resource.RLIMIT_CORE, 0)
    if sys.platform.startswith("linux") and job.get("memory_bytes"):
        # address space: a backstop to the parent's watch of real memory (macOS does not enforce RLIMIT_AS)
        lim(resource.RLIMIT_AS, int(job["memory_bytes"]) + 1024 * 1024 * 1024)
    try:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)     # a write past the size limit fails (EFBIG), no kill
    except (AttributeError, ValueError, OSError):
        pass


def _read_roots(pkg_dir: str) -> tuple[list[str], frozenset]:
    roots: set[str] = set()
    for p in list(sys.path) + [os.path.dirname(os.__file__)]:
        if p and os.path.isdir(p):
            roots.add(os.path.normcase(os.path.realpath(p)))
    roots.add(os.path.normcase(os.path.realpath(pkg_dir)))
    try:
        import zoneinfo
        for p in zoneinfo.TZPATH:
            if os.path.isdir(p):
                roots.add(os.path.normcase(os.path.realpath(p)))
    except Exception:
        pass
    files = frozenset(os.path.normcase(os.path.realpath(f)) for f in (os.devnull, "/dev/urandom", "/dev/random")
                      if os.path.exists(f))
    return sorted(roots), files


def _close_doors(job: dict) -> tuple[object, dict]:
    """Steps 5: drop the modules that reach outside, keep the real sqlite3, its dump function, _imp's creators, the
    garbage collector's switches and signal.signal for the hook only, and remove the unaudited os functions that make
    files or reach other processes. gc.garbage is replaced by an empty list: with DEBUG_SAVEALL it collected the
    frames of finished calls (the hook's among them), and frames are not audited once held."""
    import gc
    import _imp
    import _signal
    import sqlite3 as real_sqlite
    import sqlite3.dump as real_dump
    orig = {"create_builtin": _imp.create_builtin, "create_dynamic": _imp.create_dynamic,
            "exec_builtin": _imp.exec_builtin, "exec_dynamic": _imp.exec_dynamic,
            "iterdump": real_dump._iterdump, "gc.enable": gc.enable, "gc.disable": gc.disable,
            "gc.isenabled": gc.isenabled, "gc.set_debug": gc.set_debug, "gc.DEBUG_SAVEALL": gc.DEBUG_SAVEALL,
            "signal.signal": _signal.signal, "signal.default_int_handler": _signal.default_int_handler}
    if sys.platform == "darwin":
        try:
            import fcntl                     # for the hook only (where a descriptor points); the code has none
            orig["fcntl"], orig["F_GETPATH"] = fcntl.fcntl, getattr(fcntl, "F_GETPATH", 50)
        except ImportError:
            pass
    for name in list(sys.modules):
        # sqlite3.dump goes too: a real connection's iterdump() would import whatever the code put in its place
        # and hand it the real connection, so the hook keeps the dump function itself and calls it directly
        if _blocked_module(name) or name in ("sqlite3", "sqlite3.dbapi2", "_sqlite3", "sqlite3.dump"):
            sys.modules.pop(name, None)
    gc.garbage = []
    orig["loaded_names"] = frozenset(sys.modules)
    orig["loaded_ids"] = frozenset(id(m) for m in sys.modules.values())
    for mod_name in ("os", "posix", "nt"):
        mod = sys.modules.get(mod_name)
        for fn in _REMOVED_OS:
            if mod is not None and hasattr(mod, fn):
                def removed(*a, _fn=fn, **k):
                    sys.audit("pstv.blocked", f"os.{_fn}")
                    raise SandboxBlocked(f"Blocked by the sandbox: os.{_fn}")
                setattr(mod, fn, removed)
    sig = sys.modules.get("signal")
    for mod in (sig, sys.modules.get("_signal")):
        if mod is not None and hasattr(mod, "pidfd_send_signal"):
            def removed_sig(*a, **k):
                sys.audit("pstv.blocked", "signal.pidfd_send_signal")
                raise SandboxBlocked("Blocked by the sandbox: signal.pidfd_send_signal")
            mod.pidfd_send_signal = removed_sig
    logging = sys.modules.get("logging")
    if logging is not None:
        logging.currentframe = lambda: None          # frames are blocked; logging then names no caller
    gc.collect()
    return real_sqlite, orig


def _via_broker(op: str, n_args: int):
    """A stand-in the code sees for a function the hook keeps: it holds only the request's name (its __closure__
    reaches nothing), and the hook checks the request and calls the original."""
    def call(*args):
        if len(args) != n_args:
            raise TypeError(f"{op}() takes {n_args} argument(s)")
        box = list(args)
        sys.audit("pstv.broker", op, box)
        return box[-1]
    call.__name__ = call.__qualname__ = op.rsplit(".", 1)[-1]
    return call


def _guard_imp() -> None:
    """_imp's module creators and runners, the garbage collector's switches and signal.signal go through the hook
    (which keeps the originals): re-creating a dropped module such as _posixsubprocess raises no "import" audit
    event, so the check has to sit on the creator itself; DEBUG_SAVEALL and signal handlers would hand the code
    frames, which are not audited once held."""
    import _imp
    import _signal
    import gc

    def create_builtin(spec):
        box = [spec]
        sys.audit("pstv.broker", "create_builtin", box)
        return box[-1]

    def create_dynamic(spec, file=None):
        box = [spec, file]
        sys.audit("pstv.broker", "create_dynamic", box)
        return box[-1]

    _imp.create_builtin, _imp.create_dynamic = create_builtin, create_dynamic
    _imp.exec_builtin, _imp.exec_dynamic = _via_broker("exec_builtin", 1), _via_broker("exec_dynamic", 1)
    gc.enable, gc.disable = _via_broker("gc.enable", 0), _via_broker("gc.disable", 0)
    gc.set_debug = _via_broker("gc.set_debug", 1)
    _signal.signal = _via_broker("signal.signal", 2)       # signal.signal() calls this one by name


def _format_error(exc: BaseException, source_lines: list[str]) -> str:
    """The code's error for the AI: its own lines with their numbers and the last library frames, then the message.
    Frames are walked by the hook (frames are blocked for the code); the message is computed afterwards."""
    if isinstance(exc, SyntaxError):
        line = (exc.text or "").rstrip("\n")
        return f"SyntaxError: {exc.msg} (line {exc.lineno})" + (f"\n    {line.strip()}" if line.strip() else "")
    box = [exc]
    try:
        sys.audit("pstv.broker", "format_tb", box)
        frames = box[-1] if len(box) > 1 else []
    except Exception:
        frames = []
    while frames and frames[0][0] != USER_FILE:
        frames.pop(0)
    out = ["Traceback (most recent call last):"]
    lib_frames = 0
    for fname, lineno, name in frames:
        if fname == USER_FILE:
            lib_frames = 0
            text = source_lines[lineno - 1].strip() if 0 < lineno <= len(source_lines) else ""
            out.append(f'  line {lineno}, in {name}' + (f"\n    {text[:300]}" if text else ""))
        elif os.path.basename(fname) == RUNNER_FILE or fname == HOOK_FILE:
            continue                         # the sandbox's own frames (the hook, the helpers) say nothing useful
        else:
            lib_frames += 1
            if lib_frames <= 2:
                out.append(f"  (library) {os.path.basename(fname)}, line {lineno}, in {name}")
    try:
        name = type(exc).__name__
    except Exception:
        name = "Error"
    try:
        msg = str(exc)
    except Exception:
        msg = "(the error's message could not be read)"
    out.append(f"{name}: {msg[:2000]}" if msg else name)
    return "\n".join(out)


def _check_layer(layer: str, notes: list[str]) -> str:
    """The OS layer the parent (macOS) or the launcher (Linux) says is in force, checked where that is cheap: under
    Seatbelt a file outside every allowed folder cannot be opened. A claim that does not hold is recorded as none."""
    if layer == "macos-seatbelt":
        try:
            fd = os.open("/etc/hosts", os.O_RDONLY)
        except PermissionError:
            return layer
        except OSError:
            return layer                 # nothing there to test with: the parent's word stands
        os.close(fd)
        notes.append("the macOS sandbox was asked for, but a file outside the folder could still be read")
        return "none"
    return layer


def main() -> None:
    t0 = time.monotonic()
    # the launch arguments (from the parent, or the Linux launcher): where status goes, the OS layer in force
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    del sys.argv[1:]
    status_fd = int(args.get("status_fd", -1))
    _write, _set_blocking, _sleep, _clock, _fstat = os.write, os.set_blocking, time.sleep, time.monotonic, os.fstat
    failed = [0]
    try:
        st = _fstat(status_fd)
        pipe_id = (st.st_dev, st.st_ino)
    except (OSError, ValueError):
        pipe_id = None

    def status(obj: dict) -> bool:
        """Send one status line; True once it is written whole. Each line starts on a fresh line (a partial line
        the code writes to the same pipe becomes a line of its own) and fits in PIPE_BUF (512 bytes on macOS), so
        it is written in one piece. The code may have made the pipe non-blocking to make these writes fail: it is
        made blocking again and the write retried; a line that still cannot be written is counted, and the end
        line says how many were lost."""
        try:
            st = _fstat(status_fd)
            same = pipe_id is not None and (st.st_dev, st.st_ino) == pipe_id
        except (OSError, ValueError):
            same = False
        if not same:
            # the code closed the pipe and put one of its own at this number: nothing goes to it (the nonce of the
            # end line least of all), and the parent, missing lines or the end line, does not trust the run
            failed[0] += 1
            return False
        data = ("\n" + json.dumps(obj, ensure_ascii=True) + "\n").encode("ascii")
        if len(data) > 500 and "detail" in obj:
            data = ("\n" + json.dumps({**obj, "detail": str(obj["detail"])[:40]}, ensure_ascii=True)
                    + "\n").encode("ascii")[:500]
        give_up = None
        while data:
            try:
                n = _write(status_fd, data)
            except InterruptedError:
                continue
            except BlockingIOError:
                now = _clock()
                give_up = give_up or now + 2.0        # only ever reached when the code made the pipe non-blocking
                if now > give_up:
                    break
                try:
                    _set_blocking(status_fd, True)
                except OSError:
                    break
                _sleep(0.001)
                continue
            except (OSError, ValueError, TypeError):
                break
            data = data[n:]
        if data:
            failed[0] += 1
            return False
        return True

    raw = sys.stdin.buffer.read(MAX_JOB_BYTES + 1)
    job = json.loads(raw.decode("utf-8"))
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    work = os.path.normcase(os.path.realpath(job["work"]))
    os.chdir(work)
    nonce = str(job.pop("nonce", ""))

    _set_limits(job)
    for name in PRELOAD:
        try:
            __import__(name)
        except Exception:
            pass
    from pstviewer import charts, textutil, values  # noqa: F401  (loaded now: the helpers use them later)
    from pstviewer.sandboxos import file_isolated
    pkg_dir = os.path.dirname(os.path.abspath(values.__file__))
    sys.path_importer_cache.clear()
    read_roots, read_files = _read_roots(pkg_dir)

    notes = [str(n)[:300] for n in (args.get("notes") or [])][:5]
    layer = _check_layer(str(args.get("layer") or "none"), notes)
    status({"layer": layer, "notes": notes[:5]})
    if job.get("strict") and not file_isolated(layer):
        status({"refused": "strict mode needs an OS layer that isolates files, and this run has "
                           + ("none" if layer == "none" else f"only {layer}")})
        os._exit(3)

    real_sqlite, orig = _close_doors(job)
    sys.pycache_prefix = os.path.join(work, "tmp", ".no-bytecode")    # later imports compile their source
    sys.dont_write_bytecode = True
    counts = None
    if job.get("hook", True):
        # the hook and the status writer run as private copies (see _Private): nothing the code rebinds reaches them
        priv = _private_copies(real_sqlite)
        status = priv.function(status)
        install = priv.space(globals())["_install_hook"]
        counts = install(job, work, read_roots, read_files, status, priv.module(real_sqlite), orig)
        _guard_imp()
        sys.modules["sqlite3"] = _sqlite_module(real_sqlite)
        # this module is not the code's to import: its names are not what the hook uses, but nothing needs them
        for name in ("pstviewer.sandboxrun", "pstviewer.sandboxos"):
            sys.modules.pop(name, None)
        del priv, install
    else:
        sys.modules["sqlite3"] = real_sqlite      # test mode without the hook: the OS layer alone is checked
    del real_sqlite, orig

    out = _Capped(1, int(job.get("output_chars", 1_000_000)))
    err = _Capped(2, int(job.get("output_chars", 1_000_000)))
    sys.stdout, sys.stderr = out, err
    import threading
    threading.excepthook = lambda a: err.write(f"Exception in a thread: {a.exc_type.__name__}: {a.exc_value}\n")
    sess = _Session(work, job)
    ns = _namespace(sess, int(job.get("tz_min", 0)))
    code = str(job.get("code", ""))
    source_lines = code.splitlines()
    error, error_type = None, None
    status({STATUS_START: time.monotonic(), "setup": round(time.monotonic() - t0, 4)})
    try:
        compiled = compile(code, USER_FILE, "exec", dont_inherit=True)
        exec(compiled, ns)
    except SystemExit as exc:
        if exc.code not in (None, 0):
            error, error_type = f"The code stopped with exit code {exc.code!r}", "SystemExit"
    except BaseException as exc:      # the code's own error, whatever it is, is the answer
        error, error_type = _format_error(exc, source_lines), type(exc).__name__
        if isinstance(exc, RecursionError):
            sess.limits.add("recursion")
        elif isinstance(exc, MemoryError):
            sess.limits.add("memory")
        elif isinstance(exc, OSError) and getattr(exc, "errno", None) == 27:
            sess.limits.add("file_size")
    if out.dropped or err.dropped:
        sess.limits.add("output")
    out.flush()
    err.flush()
    result = {"error": error, "error_type": error_type, "tables": [sess.saved[n] for n in sess.order],
              "charts": sess.charts, "limits": sorted(sess.limits), "stdout_dropped": out.dropped,
              "stderr_dropped": err.dropped, "seconds": round(time.monotonic() - t0, 4)}
    try:
        with open(os.path.join(work, "out", "result.json"), "w", encoding="utf-8") as f:
            f.write(json.dumps(result, ensure_ascii=False, default=str))
    except Exception:
        status({"note": "result file not written"})
    # the nonce came on stdin: the code cannot have written this line. It carries the hook's own tally, so lines the
    # code kept from arriving (a full or non-blocking pipe) show as a difference the parent does not trust
    tally = {"lost": failed[0], **(counts() if counts is not None else {})}
    status({"end": nonce, "tally": tally})
    os._exit(0)
