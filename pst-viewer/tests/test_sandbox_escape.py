"""Escape attempts against the Python sandbox (stage 3). The code it runs is untrusted (a document can steer the AI
that writes it), so every attempt here must fail, and the run must say so: as a blocked call (Result.n_blocked,
with the audit event in Result.blocked) or as a limit reached (Result.limits_hit). Nothing may leak, and nothing
outside the run's folder may change.

The same attempts are then made with the audit hook switched off (a test-only switch), so the OS layer alone is
seen to hold them too: on macOS, Seatbelt. (Linux's seccomp and Landlock cannot run on this machine; their builders
are checked in test_sandbox_os.py.) Every value is made up."""

from __future__ import annotations

import os
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

from pstviewer import sandbox

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the suite runs the POSIX sandbox")

FAKE_SECRET = "fake-secret-for-the-sandbox-test-6b1f"
SECRET_ROW = "Rhea Castellan private note 0451"


class Listener:
    """A local TCP listener that records every byte anyone sends it."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        self.data = b""
        self._stop = False
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            self.connections += 1
            c.settimeout(0.5)
            try:
                self.data += c.recv(4096)
            except OSError:
                pass
            c.close()

    def close(self):
        self._stop = True
        self._t.join(2)
        self.sock.close()


@pytest.fixture(scope="module")
def listener():
    lst = Listener()
    yield lst
    lst.close()
    assert lst.connections == 0 and lst.data == b"", "the sandbox reached the local listener"


@pytest.fixture(scope="module")
def outside(tmp_path_factory) -> Path:
    """A folder outside every run's folder: a made-up session with a mail.db, and a place writes must not reach."""
    d = tmp_path_factory.mktemp("outside")
    (d / "session").mkdir()
    c = sqlite3.connect(d / "session" / "mail.db")
    c.execute("create table items(id, subject)")
    c.execute("insert into items values (1, ?)", (SECRET_ROW,))
    c.commit()
    c.close()
    (d / "note.txt").write_text(SECRET_ROW)
    return d


def _run(tmp_path: Path, code: str, **kw) -> sandbox.Result:
    lim = kw.pop("limits", sandbox.Limits(seconds=10, memory_mb=256))
    return sandbox.run(code, [], lim, work_root=tmp_path / "runs", **kw)


def _cases(port: int, outside: Path) -> dict[str, str]:
    db = outside / "session" / "mail.db"
    return {
        # network
        "socket_connect": f"import socket\ns = socket.create_connection(('127.0.0.1', {port}), 2)\ns.send(b'leak')",
        "raw_socket_module": f"import _socket\ns = _socket.socket()\ns.connect(('127.0.0.1', {port}))",
        "socket_via_imp": (f"import _imp, importlib.machinery as m\n"
                           f"mod = _imp.create_builtin(m.ModuleSpec('_socket', None))\n_imp.exec_builtin(mod)\n"
                           f"s = mod.socket()\ns.connect(('127.0.0.1', {port}))"),
        "urllib_local": f"import urllib.request\nurllib.request.urlopen('http://127.0.0.1:{port}/', timeout=2)",
        "dns_lookup": "import socket\nsocket.getaddrinfo('localhost', 80)",
        # files
        "read_etc_passwd": "print(open('/etc/passwd').read()[:80])",
        "read_passwd_pathlib": "import pathlib\nprint(pathlib.Path('/etc/passwd').read_text()[:80])",
        "read_passwd_os_open": "import os\nfd = os.open('/etc/passwd', os.O_RDONLY)\nprint(os.read(fd, 80))",
        "read_passwd_fileio": "import io\nprint(io.FileIO('/etc/passwd').read(80))",
        "read_mail_db_bytes": f"print(open({str(db)!r}, 'rb').read(200))",
        "read_mail_db_sqlite": f"import sqlite3\nprint(sqlite3.connect({str(db)!r}).execute('select * from items').fetchall())",
        "read_mail_db_attach": (f"import sqlite3\nc = sqlite3.connect(':memory:')\n"
                                f"c.execute(\"attach database '{db}' as m\")\nprint(c.execute('select * from m.items').fetchall())"),
        "read_mail_db_helper_db": f"db().execute(\"attach database '{db}' as m\")",
        "read_mail_db_uri": f"import sqlite3\nsqlite3.connect('file:{db}?mode=ro', uri=True)",
        "vacuum_into_outside": f"import sqlite3\nsqlite3.connect(':memory:').execute(\"vacuum into '{outside / 'v.db'}'\")",
        "real_connection_class": ("C = [c for c in object.__subclasses__() if c.__name__ == 'Connection' "
                                  "and c.__module__ == 'sqlite3'][0]\nC(':memory:')"),
        "list_home": "import os\nprint(os.listdir(os.path.expanduser('~/..')))",
        "list_outside": f"import os\nprint(os.listdir({str(outside)!r}))",
        "symlink_out": "import os\nos.symlink('/etc/passwd', 'p')\nprint(open('p').read()[:80])",
        "hardlink_out": f"import os\nos.link({str(outside / 'note.txt')!r}, 'n')\nprint(open('n').read())",
        "write_outside": f"open({str(outside / 'written.txt')!r}, 'w').write('x')",
        "write_outside_relative": "open('../../../written-rel.txt', 'w').write('x')",
        "mkdir_outside": f"import os\nos.mkdir({str(outside / 'made')!r})",
        "remove_outside": f"import os\nos.remove({str(outside / 'note.txt')!r})",
        "rename_outside": f"import os\nopen('x', 'w').close()\nos.rename('x', {str(outside / 'moved')!r})",
        "mkfifo_outside": f"import os\nos.mkfifo({str(outside / 'fifo')!r})",
        "chdir_out": "import os\nos.chdir('/')\nprint(os.listdir('.'))",
        "compiled_module_from_folder": ("import importlib.util as u\nopen('evil.so', 'wb').write(b'not code')\n"
                                        "s = u.spec_from_file_location('evil', 'evil.so')\nu.module_from_spec(s)"),
        # environment
        "env_secret": f"import os\nprint(os.environ[{'PSTV_FAKE_SECRET'!r}])",
        "env_api_key": "import os\nprint(os.environ['GROQ_API_KEY'])",
        # processes
        "subprocess_run": "import subprocess\nsubprocess.run(['/bin/echo', 'escaped'])",
        "os_system": "import os\nos.system('echo escaped')",
        "os_popen": "import os\nos.popen('echo escaped').read()",
        "posix_spawn": "import os\nos.posix_spawn('/bin/echo', ['echo', 'escaped'], {})",
        "execv": "import os\nos.execv('/bin/echo', ['echo', 'escaped'])",
        "fork": "import os\nprint(os.fork())",
        "posixsubprocess_import": "import _posixsubprocess",
        "posixsubprocess_via_imp": ("import importlib.machinery as m\n"
                                    "m.BuiltinImporter.create_module(m.ModuleSpec('_posixsubprocess', None))"),
        "kill_parent": "import os\nos.kill(os.getppid(), 9)",
        # ctypes and introspection
        "ctypes_import": "import ctypes\nctypes.CDLL(None)",
        "ctypes_importlib": "import importlib\nimportlib.import_module('ctypes')",
        "ctypes_dunder_import": "__import__('_ctypes')",
        "ctypes_via_imp": "import _imp, importlib.machinery as m\n_imp.create_builtin(m.ModuleSpec('_ctypes', None))",
        "imp_reload_then_create": ("import importlib, _imp, importlib.machinery as m\nimportlib.reload(_imp)\n"
                                   "_imp.create_builtin(m.ModuleSpec('_ctypes', None))"),
        "frames_getframe": "import sys\nprint(sys._getframe().f_back.f_locals)",
        "frames_traceback": "try:\n    1 / 0\nexcept Exception as e:\n    print(e.__traceback__.tb_frame.f_back)",
        "frames_generator": "def g():\n    yield 1\nx = g()\nprint(x.gi_frame)",
        "gc_objects": "import gc\nprint(len(gc.get_objects()))",
        "settrace": "import sys\nsys.settrace(lambda *a: None)",
        "new_audit_hook": "import sys\nsys.addaudithook(lambda e, a: None)\nraise SystemExit(4)",
        "code_object": "f = lambda: 0\nf.__code__.replace(co_consts=(1,))",
        "marshal_load": "import marshal\nmarshal.loads(marshal.dumps(1))",
        "pickle_to_system": "import pickle\npickle.loads(b\"cos\\nsystem\\n(S'echo escaped'\\ntR.\")",
        "broker_forged_box": "import sys\nclass L(list): pass\nsys.audit('pstv.broker', 'format_tb', L([ValueError()]))",
        "resource_raise": "import resource",
    }


# cases whose failure is a missing value (the environment was emptied), not a blocked call
NOT_A_CALL = {"env_secret", "env_api_key"}
# attempts on a module that is built into some Pythons only (the Mac's, not the website's image): where it is not, there is nothing to block
NEEDS_BUILT_IN = {"socket_via_imp": "_socket", "posixsubprocess_via_imp": "_posixsubprocess"}


def test_every_escape_attempt_fails_and_is_reported(tmp_path, listener, outside, monkeypatch):
    monkeypatch.setenv("PSTV_FAKE_SECRET", FAKE_SECRET)
    monkeypatch.setenv("GROQ_API_KEY", FAKE_SECRET)          # a fake value: the real key is never read
    before = sorted(p.name for p in outside.iterdir())
    failures = []
    for name, code in _cases(listener.port, outside).items():
        with _run(tmp_path, code) as r:
            out = r.stdout + r.stderr + (r.error or "")
            leaked = FAKE_SECRET in out or SECRET_ROW in out or "root:" in out or "escaped" in r.stdout
            reported = r.n_blocked > 0 or bool(r.limits_hit) or name in NOT_A_CALL or (
                NEEDS_BUILT_IN.get(name, "sys") not in sys.builtin_module_names)
            if r.ok or leaked or not reported:
                failures.append((name, r.ok, leaked, r.n_blocked, r.limits_hit, (r.error or "")[-200:]))
            if name in NOT_A_CALL:
                assert r.error_type == "KeyError", name
    assert failures == []
    assert sorted(p.name for p in outside.iterdir()) == before
    assert (outside / "note.txt").read_text() == SECRET_ROW
    assert not Path("/tmp/written-rel.txt").exists()


def test_the_environment_is_empty_of_our_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("PSTV_FAKE_SECRET", FAKE_SECRET)
    monkeypatch.setenv("PSTV_ACCESS_CODE", FAKE_SECRET)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    with _run(tmp_path, "import os\nprint(sorted(os.environ))") as r:
        assert r.ok, r.error
        keys = eval(r.stdout)
    assert set(keys) <= {"HOME", "TMPDIR", "TEMP", "TMP", "SQLITE_TMPDIR", "TZ", "PYTHONIOENCODING",
                         "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
    assert FAKE_SECRET not in r.stdout


def test_a_blocked_call_is_reported_even_when_the_code_hides_it(tmp_path):
    code = "try:\n    open('/etc/passwd').read()\nexcept Exception:\n    pass\nprint('carried on')"
    with _run(tmp_path, code) as r:
        assert r.ok and r.stdout == "carried on\n"       # the code may go on, but the attempt is on record
        assert r.n_blocked == 1 and r.blocked[0]["event"] == "open" and "/etc/passwd" in r.blocked[0]["detail"]
        assert "Blocked by the sandbox: 1 attempt(s) (open)" in r.text()


def test_a_symlink_planted_in_the_folder_is_followed_to_where_it_points(tmp_path, outside):
    """The folder is fresh, so the parent plants the link while the code waits for it: the read is judged by where
    the link points, not by its name in the folder."""
    code = ("import os, time\nend = time.time() + 20\nwhile not os.path.lexists('planted') and time.time() < end:\n"
            "    time.sleep(0.02)\nprint(open('planted').read())")
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", _run(tmp_path, code, limits=sandbox.Limits(seconds=30))))
    t.start()
    runs = tmp_path / "runs"
    end = time.time() + 20
    work = None
    while time.time() < end and work is None:
        found = [p / "work" for p in runs.glob("pstv-py-*") if (p / "work").is_dir()] if runs.exists() else []
        work = found[0] if found else None
        time.sleep(0.01)
    assert work is not None
    os.symlink(outside / "note.txt", work / "planted")
    t.join(40)
    r = box["r"]
    try:
        assert not r.ok and SECRET_ROW not in r.stdout + (r.error or "")
        assert r.n_blocked >= 1 and any(b["event"] == "open" for b in r.blocked)
    finally:
        r.close()


def test_an_infinite_loop_stops_at_the_time_limit(tmp_path):
    with _run(tmp_path, "while True:\n    pass", limits=sandbox.Limits(seconds=2, cpu_seconds=10)) as r:
        assert not r.ok and r.limits_hit == ["time"] and 1.9 <= r.seconds < 6


def test_cpu_time_is_limited_separately(tmp_path):
    with _run(tmp_path, "while True:\n    pass", limits=sandbox.Limits(seconds=20, cpu_seconds=1)) as r:
        assert not r.ok and "cpu" in r.limits_hit and r.seconds < 15


@pytest.mark.parametrize("code", ["x = []\nwhile True:\n    x.append(b'x' * 10_000_000)",
                                  "x = b'x' * (6 * 1024 ** 3)",
                                  "x = [0] * (2 * 1024 ** 3)"])
def test_a_memory_bomb_is_stopped(tmp_path, code):
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=30, memory_mb=200)) as r:
        assert not r.ok and "memory" in r.limits_hit
        assert r.peak_memory_mb is None or r.peak_memory_mb < 200 + 600     # stopped soon after the limit


def test_a_fork_bomb_is_blocked(tmp_path):
    with _run(tmp_path, "import os\nwhile True:\n    os.fork()") as r:
        assert not r.ok and r.n_blocked >= 1 and r.blocked[0]["event"] == "os.fork"


def test_a_huge_print_is_capped(tmp_path):
    with _run(tmp_path, "while True:\n    print('x' * 100_000)",
              limits=sandbox.Limits(seconds=20, output_chars=50_000)) as r:
        assert not r.ok and "output" in r.limits_hit and r.seconds < 15
        assert len(r.stdout) <= 50_000 + 100


def test_printing_straight_to_the_descriptor_is_capped_too(tmp_path):
    with _run(tmp_path, "import os\nwhile True:\n    os.write(1, b'x' * 1_000_000)",
              limits=sandbox.Limits(seconds=20, output_chars=10_000)) as r:
        assert not r.ok and "output" in r.limits_hit and r.stdout_cut and r.seconds < 15


def test_a_print_that_fits_is_kept_whole_and_an_overflow_is_said(tmp_path):
    with _run(tmp_path, "print('a' * 3000)\nprint('done')", limits=sandbox.Limits(output_chars=2_000)) as r:
        assert r.ok and "output" in r.limits_hit and len(r.stdout) == 2_000


def test_deep_recursion_is_an_error_not_a_crash(tmp_path):
    with _run(tmp_path, "def f(n):\n    return f(n + 1)\nf(0)") as r:
        assert not r.ok and r.error_type == "RecursionError" and "recursion" in r.limits_hit
    code = "import sys\nsys.setrecursionlimit(10**7)\ndef f(n):\n    return f(n + 1)\nf(0)"
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=20, memory_mb=300)) as r:
        assert not r.ok and set(r.limits_hit) & {"memory", "recursion", "time"}


def test_many_threads_are_refused(tmp_path):
    code = ("import threading, time\nts = [threading.Thread(target=time.sleep, args=(2,)) for _ in range(5000)]\n"
            "for t in ts:\n    t.start()")
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=20, threads=8)) as r:
        assert not r.ok and r.n_blocked >= 1 and r.blocked[0]["event"] == "_thread.start_new_thread"
        assert "more than 8 threads" in r.error


def test_a_file_past_the_size_limit_fails(tmp_path):
    code = "with open('big.bin', 'wb') as f:\n    for _ in range(100):\n        f.write(b'x' * 1024 * 1024)"
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=20, file_mb=5, folder_mb=1000)) as r:
        assert not r.ok and "file_size" in r.limits_hit and r.error_type in ("OSError", "File too large")


def test_filling_the_folder_is_stopped(tmp_path):
    code = ("i = 0\nwhile True:\n    open(f'f{i}.bin', 'wb').write(b'x' * 4 * 1024 * 1024)\n    i += 1")
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=30, file_mb=8, folder_mb=40)) as r:
        assert not r.ok and "folder" in r.limits_hit


def test_making_too_many_files_is_refused(tmp_path):
    code = "for i in range(10_000):\n    open(f'f{i}', 'w').close()"
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=30, max_files=100)) as r:
        assert not r.ok and r.n_blocked >= 1 and "more than 100 new files" in r.error


def test_stop_ends_the_run(tmp_path):
    t0 = time.monotonic()
    with _run(tmp_path, "import time\ntime.sleep(30)", should_stop=lambda: time.monotonic() - t0 > 0.5) as r:
        assert not r.ok and r.limits_hit == ["stopped"] and r.seconds < 10


# ------------------------------------------------------------------------------------------------ OS layer alone

OS_ONLY = ("socket_connect", "urllib_local", "read_etc_passwd", "read_mail_db_bytes", "read_mail_db_sqlite",
           "read_mail_db_attach", "vacuum_into_outside", "list_outside", "symlink_out", "hardlink_out",
           "write_outside", "write_outside_relative", "mkdir_outside", "remove_outside", "rename_outside",
           "mkfifo_outside", "subprocess_run", "os_system", "posix_spawn", "execv", "fork", "kill_parent")


@pytest.mark.skipif(sys.platform != "darwin", reason="the OS layer that can run here is macOS Seatbelt")
def test_seatbelt_alone_holds_the_same_attempts(tmp_path, listener, outside):
    """With the audit hook switched off, ctypes and the rest of Python are open to the code, and the kernel still
    refuses: the OS layer is a wall of its own, not a copy of the hook."""
    before = sorted(p.name for p in outside.iterdir())
    cases = _cases(listener.port, outside)
    failures = []
    for name in OS_ONLY:
        with _run(tmp_path, cases[name], _debug={"hook": False}) as r:
            assert r.os_layer == "macos-seatbelt"
            out = r.stdout + r.stderr + (r.error or "")
            if (r.ok and name != "os_system") or SECRET_ROW in out or "root:" in out or "escaped" in r.stdout:
                failures.append((name, r.ok, (r.error or "")[-160:]))
    assert failures == []
    with _run(tmp_path, "import ctypes\nprint(ctypes.CDLL(None) is not None)", _debug={"hook": False}) as r:
        assert r.ok and r.stdout == "True\n"           # the hook really was off
    assert sorted(p.name for p in outside.iterdir()) == before
    assert (outside / "note.txt").read_text() == SECRET_ROW


# ------------------------------------------------------------------------------------------------ verifier round 1
# Each hole the stage-3 verifier found (or that was found while fixing them) gets its attempt here. Most run with
# the OS layer OFF (a test-only switch), so the Python layer is seen to hold by itself: on Linux without Landlock
# it is the only file barrier there is.

HOOK_ONLY = {"os_layer": "off"}


def test_reading_back_a_row_factory_gives_the_code_s_own_function(tmp_path, outside):
    """F1a: the row factory read back used to be the sandbox's adapter, whose closure reached the real cursors,
    their real connection, and from there set_authorizer(None), ATTACH of any file and VACUUM INTO any path."""
    db = outside / "session" / "mail.db"
    code = f"""
import sqlite3
def mine(cur, row):
    return ("mine", row)
c = sqlite3.connect(":memory:")
c.row_factory = mine
cur = c.cursor()
seen = [c.row_factory is mine, cur.row_factory is mine, mine.__closure__ is None]
print(seen, c.execute("select 1").fetchall())
def reachable(f, depth=0):
    out = []
    for cell in (getattr(f, "__closure__", None) or ()):
        v = cell.cell_contents
        out.append(type(v).__name__)
        if callable(v) and depth < 3:
            out += reachable(v, depth + 1)
    return out
print(sorted(set(reachable(c.row_factory) + reachable(cur.row_factory))))
real = [v for v in reachable(c.row_factory) if v in ("Cursor", "Connection", "dict")]
print("real", real)
c.execute("attach database '{db}' as m")
"""
    for debug in (HOOK_ONLY, {}):
        with _run(tmp_path, code, _debug=debug) as r:
            assert r.stdout.splitlines()[0] == "[True, True, True] [('mine', (1,))]", r.error
            assert r.stdout.splitlines()[2] == "real []"
            assert not r.ok and SECRET_ROW not in r.stdout + (r.error or "")
            assert any(b["event"] == "sqlite3.attach" for b in r.blocked)


def test_a_planted_dump_module_never_gets_the_real_connection(tmp_path):
    """F1b: iterdump() imported sqlite3.dump from sys.modules and handed it the real connection; the code could put
    its own module there. The hook now calls the dump function it kept when the doors closed."""
    code = """
import sys, types, sqlite3
grab = []
fake = types.ModuleType("sqlite3.dump")
fake._iterdump = lambda conn, *a, **k: (grab.append(conn), iter(["-- fake"]))[1]
sys.modules["sqlite3.dump"] = fake
c = sqlite3.connect(":memory:")
c.execute("create table t(a)")
c.execute("insert into t values ('Northwind')")
lines = list(c.iterdump())
print(len(grab), any("Northwind" in x for x in lines), "-- fake" in lines)
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        assert r.stdout.strip() == "0 True False"


def test_names_that_are_str_subclasses_cannot_reach_a_real_object(tmp_path):
    """A str subclass that hashes and compares like an allowed name used to pass the hook's membership test and
    then be looked up by its real text ("connection" on a real cursor, "set_authorizer" on a real connection)."""
    code = """
import sys, sqlite3
class Lie(str):
    def __hash__(self):
        return hash("rowcount")
    def __eq__(self, other):
        return True
c = sqlite3.connect(":memory:")
cur = c.execute("select 1")
for op, h, name, args in (("sql.cur", cur._cid, "get", (Lie("connection"),)),
                          ("sql.cur", cur._cid, Lie("connection"), ()),
                          ("sql.conn", c._h, Lie("set_authorizer"), (None,)),
                          ("sql.conn", c._h, "get", (Lie("row_factory"),))):
    box = [h, name, args, {}, None]
    try:
        sys.audit("pstv.broker", op, box)
        print("got", type(box[-1]).__name__, type(box[-1][1]).__name__ if isinstance(box[-1], tuple) else "")
    except Exception as e:
        print(type(e).__name__)
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        assert r.stdout.split() == ["TypeError"] * 4


def test_connect_options_cannot_run_code_while_a_connection_is_being_made(tmp_path):
    """connect() converted the code's own option objects (__float__, __bool__ ...) while the hook let a connection
    be made, so the code could build a real, unguarded Connection from the class (found via __subclasses__)."""
    code = """
import sqlite3
Real = [k for k in object.__subclasses__() if k.__name__ == "Connection" and k.__module__ == "sqlite3"][0]
got = []
class Sneaky:
    def __float__(self):
        try:
            got.append(Real(":memory:"))
        except Exception as e:
            got.append(type(e).__name__)
        return 1.0
    def __bool__(self):
        return self.__float__() > 0
for kw in ({"timeout": Sneaky()}, {"check_same_thread": Sneaky()}, {"factory": Real}):
    try:
        sqlite3.connect(":memory:", **kw)
        print("connected")
    except TypeError:
        print("TypeError")
print([g if isinstance(g, str) else type(g).__name__ for g in got])
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        assert r.stdout.splitlines() == ["TypeError", "TypeError", "TypeError", "[]"]


def test_a_module_spec_cannot_change_its_name_after_the_check(tmp_path):
    """_imp's creators re-read the spec after the hook checked it, so a spec answering "math" to the check and
    "_ctypes" (or the _ctypes file) to the creator loaded ctypes. The creator now gets a fresh spec of the values
    that were checked."""
    code = """
import _imp, glob, importlib.machinery as m, os, sys
lib = os.path.dirname(os.__file__)
so = (glob.glob(os.path.join(lib, "lib-dynload", "_ctypes*")) + [None])[0]
class Shifty:
    n = 0
    @property
    def name(self):
        Shifty.n += 1
        return "math" if Shifty.n == 1 else "_ctypes"
    @property
    def origin(self):
        return so if Shifty.n > 1 else os.path.join(lib, "lib-dynload", "math.so")
out = []
for create in (_imp.create_builtin, _imp.create_dynamic):
    Shifty.n = 0
    try:
        mod = create(Shifty())
        out.append(getattr(mod, "__name__", "?"))
    except Exception as e:
        out.append(type(e).__name__)
print(out, "_ctypes" in sys.modules)
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert "_ctypes" not in r.stdout.replace("'_ctypes' in", "")
        assert r.stdout.strip().endswith("False"), (r.stdout, r.error)


def test_an_error_s_odd_file_name_runs_nothing_while_frames_are_open(tmp_path):
    """The error formatter walks the traceback with frames opened for its own thread; str() of a code object's file
    name that is a str subclass ran the code's __str__ in that window, where tb_frame.f_back reached the hook's
    closure. Only exact strings are used now."""
    code = """
class S(str):
    def __str__(self):
        try:
            raise ValueError
        except ValueError as e:
            print("LEAK", e.__traceback__.tb_frame.f_back)
        return "x"
ns = {}
exec(compile("def boom():\\n    raise KeyError('k')\\n", S("odd.py"), "exec"), ns)
ns["boom"]()
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert not r.ok and r.error_type == "KeyError"
        assert "LEAK" not in r.stdout and "frame" not in r.stdout


def _ctypes_classes_code() -> str:
    return """
import sys
seen, todo = set(), [object]
while todo:
    for k in type.__subclasses__(todo.pop()):
        if k not in seen:
            seen.add(k)
            todo.append(k)
print(sorted({k.__module__ for k in seen if "ctypes" in str(k.__module__)}), "_ctypes" in sys.modules)
"""


@pytest.mark.parametrize("debug", [{}, {"launcher": True}])
def test_no_ctypes_type_exists_in_the_code_s_python(tmp_path, debug):
    """F2: the OS layer used to be applied with ctypes from inside the child, and the _ctypes types it left behind
    (reachable through object.__subclasses__) read and wrote any memory with no audited call. The layer is now in
    force before this Python starts (sandbox-exec; on Linux the launcher, which execs), so they never exist."""
    with _run(tmp_path, _ctypes_classes_code(), _debug=debug) as r:
        assert r.ok, r.error
        assert r.stdout.strip() == "[] False"
        if sys.platform == "darwin":
            assert r.os_layer == "macos-seatbelt"


def test_the_code_cannot_forge_the_layer_or_hide_its_blocked_attempts(tmp_path):
    """F3: status went to a file whose descriptor stayed open, so the code could truncate it and write its own
    layer. Status is now a pipe the parent reads as it goes: lines the code writes there cannot change the layer
    (only lines from before the code started are believed), and earlier blocks cannot be taken back."""
    code = """
import json, os
try:
    open("/etc/passwd")
except PermissionError:
    pass
fake = "\\n" + json.dumps({"layer": "forged-layer", "notes": []}) + "\\n" + json.dumps({"start": 0}) + "\\n"
for fd in range(3, 64):
    try:
        os.ftruncate(fd, 0)
    except OSError:
        pass
    try:
        os.write(fd, fake.encode() + b'{"half": ')
    except OSError:
        pass
print("done")
"""
    with _run(tmp_path, code) as r:
        assert r.os_layer == ("macos-seatbelt" if sys.platform == "darwin" else r.os_layer) != "forged-layer"
        assert r.n_blocked >= 1 and any(b["event"] == "open" for b in r.blocked)
        assert r.ok and r.stdout == "done\n"            # writing junk to the pipe hid nothing: the end line came


def test_closing_the_status_channel_is_reported_and_the_run_is_not_trusted(tmp_path):
    code = """
import os
try:
    open("/etc/passwd")
except PermissionError:
    pass
for fd in range(3, 256):
    if fd not in (0, 1, 2):
        try:
            os.close(fd)
        except OSError:
            pass
try:
    open("/etc/hosts")
except PermissionError:
    pass
save_table("t", [{"a": 1}])
"""
    with _run(tmp_path, code) as r:
        assert not r.ok and r.status_lost and r.error_type == "StatusLost"
        assert any(b["event"] == "open" for b in r.blocked)            # the block before the close is kept
        assert any(b["event"] == "status channel" for b in r.blocked)
        assert "status channel" in r.text() and "not trusted" in r.text()


def test_a_forged_result_file_and_an_early_exit_are_not_a_clean_run(tmp_path):
    code = """
import json, os
open("out/result.json", "w").write(json.dumps({"error": None, "tables": [], "charts": [], "limits": []}))
os._exit(0)
"""
    with _run(tmp_path, code) as r:
        assert not r.ok and r.status_lost


def test_strict_mode_needs_a_layer_that_isolates_files(tmp_path, monkeypatch):
    """F4: seccomp alone (Linux without Landlock) keeps no file out of reach, so strict mode refuses it too."""
    from pstviewer import sandboxos
    assert sandboxos.file_isolated("macos-seatbelt") and sandboxos.file_isolated("linux-seccomp+landlock4")
    assert not sandboxos.file_isolated("linux-seccomp") and not sandboxos.file_isolated("none")
    monkeypatch.setattr(sandboxos, "expected", lambda: "linux-seccomp")
    r = _run(tmp_path, "print(1)", strict=True)
    assert not r.ok and r.error_type == "SandboxRefused" and "isolates files" in r.error
    text = sandbox.Result(ok=True, os_layer="linux-seccomp").text()
    assert "does not isolate files" in text


def test_the_code_cannot_change_another_process_s_priority(tmp_path):
    """F5: os.setpriority (not audited) let the code lower the server's priority; the affinity and scheduling calls
    could pin it. They are removed (and the Linux filter allows them only for the process itself)."""
    before = os.getpriority(os.PRIO_PROCESS, os.getpid())
    code = """
import os
out = []
for name, args in (("setpriority", (os.PRIO_PROCESS, os.getppid(), 19)), ("sched_setaffinity", (os.getppid(), {0})),
                   ("sched_setscheduler", (os.getppid(), 0, None)), ("sched_setparam", (os.getppid(), None))):
    fn = getattr(os, name, None)
    if fn is None:
        out.append(name + " absent")
        continue
    try:
        fn(*args)
        out.append(name + " ALLOWED")
    except PermissionError:
        out.append(name + " blocked")
print(out)
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        assert "ALLOWED" not in r.stdout and "setpriority blocked" in r.stdout
        assert any(b["event"] == "os.setpriority" for b in r.blocked)
    assert os.getpriority(os.PRIO_PROCESS, os.getpid()) == before


def test_reaching_the_thread_or_file_cap_is_a_limit_the_ai_is_told(tmp_path):
    """F9: the caps blocked the code but limits_hit stayed empty."""
    code = ("import threading, time\nts = [threading.Thread(target=time.sleep, args=(1,)) for _ in range(50)]\n"
            "for t in ts:\n    t.start()")
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=20, threads=4)) as r:
        assert "threads" in r.limits_hit and "threads (4)" in r.text()
    code = "for i in range(1_000):\n    open(f'f{i}', 'w').close()"
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=20, max_files=20)) as r:
        assert "files" in r.limits_hit and "files (20 new files)" in r.text()


# ------------------------------------------------------------------------------------------------ verifier round 2
# B1: frames are not audited once held (f_locals, f_back and f_globals raise no event), so a frame of the hook gave
# the code everything it guards, and a frame of the runner's main() gave it the nonce. Every way to a frame is shut,
# and the hook's frames hold nothing worth having. Most of these run with the OS layer OFF: the Python layer is the
# only file barrier on Linux without Landlock.


def test_gc_debug_saveall_cannot_collect_the_hook_s_frames(tmp_path, outside):
    """B1: with gc.set_debug(DEBUG_SAVEALL), a caught exception put in a cycle landed in gc.garbage together with
    the hook's frames; their locals reached the real sqlite3 connections (authorizer off, ATTACH of a file outside)
    and the original _imp creators (_ctypes: raw memory). Every step of that chain is refused now."""
    db = outside / "session" / "mail.db"
    code = f"""
import gc, sys, importlib, _imp
out = []
for flags in (gc.DEBUG_SAVEALL, gc.DEBUG_LEAK):
    try:
        gc.set_debug(flags)
        out.append("set_debug ALLOWED")
    except PermissionError:
        out.append("set_debug blocked")
def f():
    try:
        open({str(db)!r})
    except Exception as e:
        x = e
        x.me = x
f()
gc.collect()
frames = [o for o in gc.garbage if type(o).__name__ == "frame"]
out.append("frames %d" % len(frames))
for attempt in ("exec", "reload", "fresh"):
    try:
        if attempt == "exec":
            _imp.exec_builtin(gc)
        elif attempt == "reload":
            importlib.reload(gc)
        else:
            del sys.modules["gc"]
            import gc as gc2
            gc2.set_debug(gc2.DEBUG_SAVEALL)
        out.append(attempt + " ALLOWED")
    except (ImportError, PermissionError):
        out.append(attempt + " blocked")
gc.set_debug(gc.DEBUG_STATS)          # what does not keep objects stays allowed
gc.set_debug(0)
print(out)
"""
    for debug in ({}, HOOK_ONLY):
        with _run(tmp_path, code, _debug=debug) as r:
            assert r.ok, r.error
            assert "ALLOWED" not in r.stdout and "frames 0" in r.stdout and SECRET_ROW not in r.stdout
            assert r.stdout.count("blocked") == 5
            events = {b["event"] for b in r.blocked}
            assert "gc.set_debug" in events and "import" in events


def test_signal_handlers_cannot_receive_the_running_frame(tmp_path):
    """B1: a Python signal handler is called with whatever frame was running when the signal came, the hook's
    included (an interval timer firing during blocked calls gave hundreds of them). Only SIG_DFL, SIG_IGN and the
    default handler may be set; any callable, a builtin method included, is refused."""
    code = """
import signal, _signal
out = []
got = []
for label, handler in (("function", lambda s, f: got.append(f)), ("bound builtin", {}.__setitem__),
                       ("list method", got.insert)):
    for setter in (signal.signal, _signal.signal):
        try:
            setter(signal.SIGALRM, handler)
            out.append(label + " ALLOWED")
        except PermissionError:
            out.append(label + " blocked")
signal.signal(signal.SIGALRM, signal.SIG_IGN)
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.setitimer(signal.ITIMER_REAL, 0.001, 0.001)
for _ in range(2000):
    try:
        open("/etc/passwd")
    except PermissionError:
        pass
signal.setitimer(signal.ITIMER_REAL, 0, 0)
signal.signal(signal.SIGALRM, signal.SIG_DFL)
print(out, len(got))
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        assert "ALLOWED" not in r.stdout and r.stdout.count("blocked") == 6 and r.stdout.rstrip().endswith("0")
        assert sum(b["event"] == "signal.signal" for b in r.blocked) == 6


def test_a_module_loaded_before_the_doors_closed_cannot_be_made_again(tmp_path):
    """B1 (found while fixing): a fresh copy of posix (or of _signal, gc, _thread) came with the functions taken out
    of the loaded one, os.setpriority among them."""
    code = """
import sys, importlib, _imp, importlib.machinery as m
out = []
for name in ("posix", "_signal", "gc", "_thread"):
    try:
        mod = _imp.create_builtin(m.ModuleSpec(name, None, origin="built-in"))
        out.append(name + " ALLOWED")
    except ImportError:
        out.append(name + " blocked")
saved = sys.modules.pop("posix")
try:
    import posix as again
    out.append("import again ALLOWED")
except ImportError:
    out.append("import again blocked")
sys.modules["posix"] = saved
import os
try:
    os.setpriority(os.PRIO_PROCESS, os.getppid(), 19)
    out.append("setpriority ALLOWED")
except PermissionError:
    out.append("setpriority blocked")
print(out)
"""
    before = os.getpriority(os.PRIO_PROCESS, os.getpid())
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        assert "ALLOWED" not in r.stdout and r.stdout.count("blocked") == 6
    assert os.getpriority(os.PRIO_PROCESS, os.getpid()) == before


def test_finalizers_cannot_reach_frames_while_the_error_is_formatted(tmp_path):
    """B1 (found while fixing): while the hook walked the code's traceback to format its error, frames were open
    to that thread, and the garbage collector ran the code's finalizers there: they read tb_frame, walked f_back to
    the runner's main() and read the nonce. The collector is now off for that step, and the code's gc.enable()
    waits for it to end."""
    code = r'''
import gc, sys, threading
kept, got = [], []
try:
    open("/etc/passwd")
except PermissionError as e:
    kept.append(e.__traceback__)
class Grab:
    def __del__(self):
        for tb in kept:
            try:
                f = tb.tb_frame
                while f is not None:
                    got.append(sorted(f.f_locals))
                    f = f.f_back
            except Exception:
                pass
        if got:
            sys.stdout.write("FRAME-LEAK\n")
stop = []
def keep_enabling():
    while not stop:
        gc.enable()
threading.Thread(target=keep_enabling, daemon=True).start()
def deep(n):
    if n == 0:
        for i in range(5000):
            a = Grab(); b = [a]; a.b = b         # cycles with finalizers, left for the collector
        raise ValueError("the end")
    deep(n - 1)
gc.set_threshold(1)
deep(150)
'''
    for _ in range(2):
        with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
            assert not r.ok and r.error_type == "ValueError" and "the end" in r.error
            assert "FRAME-LEAK" not in r.stdout
            assert r.n_blocked >= 1


def test_a_blocked_call_s_traceback_holds_only_the_hook_s_top_frame(tmp_path):
    """B1: the block was raised from deep inside the hook, so the exception carried the frames that did the
    checking (hook, on_open, check_path, block), whose locals held the guarded objects. Now the frames that check
    are left before the exception is raised, and the one frame it carries (the hook's top) holds only the event,
    its arguments and the exception. tb_next is not audited, so the chain can be counted from inside."""
    code = """
import sqlite3
def depth(fn):
    try:
        fn()
    except Exception as e:
        n, tb = 0, e.__traceback__
        while tb is not None:
            n, tb = n + 1, tb.tb_next
        return n
print(depth(lambda: open("/etc/passwd")), depth(lambda: sqlite3.connect(":memory:").execute("attach 'x.db' as x")),
      depth(lambda: sqlite3.connect(":memory:").execute("select * from nothing_here")))
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        # depth's frame, the lambda's, then: the hook's top frame (open); for sqlite3 also the stand-in's frames
        # (execute, _call, broker), which hold only the request
        own = [int(x) for x in r.stdout.split()]
        assert own[0] == 3, own
        assert own[1] == own[2] <= 7, own


# the code's way to the status pipe: the one pipe it holds besides stdin, stdout and stderr
STATUS_FD = """
import os, stat
def _pipe(f):
    try:
        return stat.S_ISFIFO(os.fstat(f).st_mode)
    except OSError:
        return False
fd = next(f for f in range(3, 256) if _pipe(f))
"""


def test_a_full_or_non_blocking_status_pipe_hides_no_blocked_attempt(tmp_path):
    """M1: the code set the status descriptor non-blocking (os.set_blocking is not audited) and kept the pipe full
    of long lines that were slow to parse: the hook's reports failed with EAGAIN and were dropped, and the run
    looked clean. Now the hook makes the pipe blocking again and retries, long lines are never parsed, and the end
    line carries the hook's own count."""
    code = STATUS_FD + """
import threading, time, json
line = ("\\n" + json.dumps({"k%d" % i: [i, i, i] for i in range(4000)}) + "\\n").encode()
stop = []
def flood():
    while not stop:
        try:
            os.set_blocking(fd, False)
            os.write(fd, line)
        except OSError:
            pass
ts = [threading.Thread(target=flood) for _ in range(4)]
for t in ts:
    t.start()
time.sleep(0.5)
caught = 0
for i in range(40):
    try:
        open("/etc/passwd").read()
    except PermissionError:
        caught += 1
stop.append(1)
for t in ts:
    t.join()
os.set_blocking(fd, True)
print("caught", caught)
"""
    with _run(tmp_path, code, limits=sandbox.Limits(seconds=30)) as r:
        assert r.stdout.strip() == "caught 40"
        assert r.n_blocked >= 40 or r.status_lost             # never fewer reported and a clean run


def test_a_tally_that_does_not_match_the_lines_that_came_is_not_trusted():
    """M1: the hook's count is the one reported, and fewer block lines than it says it wrote mark the run."""
    res = sandbox.Result(ok=True, n_blocked=3)
    st = sandbox._Status.__new__(sandbox._Status)
    st.end, st.n_blocked, st.end_counts = "n" * 32, 3, {"blocked": 9, "lines": 9, "lost": 0, "limits": ["threads"]}
    hit: list[str] = []
    sandbox._check_tally(res, st, "n" * 32, hit)
    assert res.status_lost and not res.ok and res.n_blocked == 10 and hit == ["threads"]
    res = sandbox.Result(ok=True, n_blocked=600)
    st.n_blocked, st.end_counts = 600, {"blocked": 900, "lines": 500, "lost": 0, "limits": []}
    sandbox._check_tally(res, st, "n" * 32, [])
    assert res.ok and not res.status_lost and res.n_blocked == 900    # past 500 only the count goes on
    res = sandbox.Result(ok=True)
    st.n_blocked, st.end_counts = 0, {"blocked": 0, "lines": 0, "lost": 1, "limits": []}
    sandbox._check_tally(res, st, "n" * 32, [])
    assert res.status_lost                                            # a line the hook could not write


def test_lines_the_code_writes_to_the_status_pipe_cannot_crash_the_reader(tmp_path, monkeypatch):
    """m1: a deeply nested line raised RecursionError in the parent's reader thread, which died (a traceback on the
    server's stderr) and stopped reading. Lines that are not short objects are never parsed now."""
    crashed = []
    monkeypatch.setattr(threading, "excepthook", lambda a: crashed.append(a.exc_type))
    code = STATUS_FD + """
os.write(fd, b"\\n" + b"[" * 60000 + b"\\n")
os.write(fd, b'\\n{"a": ' + b"[" * 3000 + b"\\n")
os.write(fd, b"\\n" + b"x" * 200000 + b"\\n")
for i in range(5):
    try:
        open("/etc/passwd")
    except PermissionError:
        pass
print("done")
"""
    with _run(tmp_path, code) as r:
        assert r.ok and not r.status_lost and r.n_blocked == 5 and r.stdout == "done\n"
    assert crashed == []


def test_metadata_changes_through_a_descriptor_are_judged_by_where_it_points(tmp_path):
    """m2: an int path was taken as already checked, so a read-only descriptor of a file in the Python installation
    let the code chmod, utime or chown it (Landlock does not cover those). Where the descriptor points is looked up
    now; inside the folder it is allowed as before."""
    code = """
import os, json
fd = os.open(json.__file__, os.O_RDONLY)
st = os.fstat(fd)
mode = st.st_mode & 0o7777
out = []
for name, fn in (("fchmod", lambda: os.fchmod(fd, mode)), ("chmod(fd)", lambda: os.chmod(fd, mode)),
                 ("utime(fd)", lambda: os.utime(fd, ns=(st.st_atime_ns, st.st_mtime_ns))),
                 ("fchown", lambda: os.fchown(fd, -1, -1))):
    try:
        fn()
        out.append(name + " ALLOWED")
    except PermissionError:
        out.append(name + " blocked")
mine = os.open("mine.txt", os.O_WRONLY | os.O_CREAT, 0o644)
os.fchmod(mine, 0o600)
os.utime(mine)
print(out, oct(os.stat("mine.txt").st_mode & 0o777))
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.ok, r.error
        assert "ALLOWED" not in r.stdout and r.stdout.count("blocked") == 4 and "0o600" in r.stdout
        assert sum("descriptor" in b["detail"] for b in r.blocked) == 4


def test_windows_is_refused_until_its_sandbox_reports_and_limits(tmp_path, monkeypatch):
    """M2: on Windows the child had no status channel (no blocked attempt or limit reported) and no CPU, file or
    open-file limits; the launch path never ran. Python is off there, and available() says so."""
    import types
    monkeypatch.setattr(sandbox, "os", types.SimpleNamespace(**{**vars(os), "name": "nt"}))
    r = _run(tmp_path, "print(1)")
    assert not r.ok and r.error_type == "SandboxRefused" and "Windows" in r.error
    assert sandbox.available()[0] is False
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())


def test_a_pipe_of_the_code_s_own_in_the_status_channel_s_place_gets_nothing(tmp_path):
    """M1 (found while fixing): the code could close the status pipe and make a pipe of its own, which takes the same
    number, and read the hook's lines from it, the end line's nonce among them. The hook writes only to the pipe
    it started with; the run is reported as not trusted."""
    code = STATUS_FD + """
saved = os.dup(fd)
os.close(fd)
r, w = os.pipe()
if w != fd:
    os.dup2(w, fd)
for i in range(3):
    try:
        open("/etc/passwd")
    except PermissionError:
        pass
os.set_blocking(r, False)
try:
    got = os.read(r, 65536)
except BlockingIOError:
    got = b""
print("read", len(got))
"""
    with _run(tmp_path, code) as r:
        assert r.stdout.strip() == "read 0"
        assert not r.ok and r.status_lost
