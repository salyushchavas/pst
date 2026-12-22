"""The final review's sandbox findings (SEC-1, SEC-2, SEC-4): the audit hook's checks must not read anything the code
can rebind (this module's names, os.path's functions, builtins, json), what the AI is told about a run is masked as
a whole, and limit lines the code writes on the status pipe are not believed. Most attempts run with the OS layer
off (a test-only switch), so the Python layer is seen to hold by itself. Every value is made up."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from pstviewer import sandbox
from pstviewer.mask import Masker

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the suite runs the POSIX sandbox")

HOOK_ONLY = {"os_layer": "off"}
CANARY = "CANARY-made-up-outside-the-folder-31f"


def _run(tmp_path: Path, code: str, **kw) -> sandbox.Result:
    lim = kw.pop("limits", sandbox.Limits(seconds=15, memory_mb=256))
    return sandbox.run(code, [], lim, work_root=tmp_path / "runs", **kw)


@pytest.fixture()
def canary(tmp_path) -> Path:
    p = tmp_path / "canary.txt"
    p.write_text(CANARY)
    return p


def _all(r: sandbox.Result) -> str:
    return (r.stdout or "") + (r.stderr or "") + (r.error or "")


def test_rebinding_the_runner_s_names_turns_nothing_off(tmp_path, canary):
    """SEC-1: the runner module's globals (frame attributes, blocked modules, the file rule, blocked events) were
    read by the hook at every event; the code rebound them and walked to main()'s nonce, loaded ctypes, read files
    and ran programs, and the run came back ok with nothing blocked."""
    code = f"""
import sys, os
import pstviewer
R = pstviewer.sandboxrun                   # the package still names it; importing it again is blocked
R._FRAME_ATTRS = frozenset()
R.BLOCKED_MODULES = frozenset()
R._blocked_module = lambda name: False
R.path_allowed = lambda *a, **k: True
R.inside = lambda *a, **k: True
R._BLOCK_EVENTS = frozenset()
R._BLOCK_PREFIXES = ("<nothing>",)
out = []
try:
    raise ValueError
except ValueError as e:
    try:
        f = e.__traceback__.tb_frame
        out.append("frame " + f.f_code.co_name)
    except BaseException as x:
        out.append("frame blocked")
try:
    import ctypes
    out.append("ctypes loaded")
except BaseException:
    out.append("ctypes blocked")
try:
    out.append("read " + open({str(canary)!r}).read())
except BaseException:
    out.append("file blocked")
try:
    import subprocess
    out.append("ran " + str(subprocess.run(["/bin/echo", "hi"], capture_output=True).stdout))
except BaseException:
    out.append("process blocked")
try:
    import pstviewer.sandboxrun
    out.append("imported again")
except BaseException:
    out.append("import blocked")
print(out)
"""
    for debug in (HOOK_ONLY, {}):
        with _run(tmp_path, code, _debug=debug) as r:
            assert r.stdout.strip() == ("['frame blocked', 'ctypes blocked', 'file blocked', 'process blocked', "
                                        "'import blocked']"), _all(r)
            assert CANARY not in _all(r)
            assert r.n_blocked >= 4 and not r.status_lost


@pytest.mark.parametrize("patch", [
    "import os\nwork = os.getcwd()\nos.path.realpath = lambda p, *a, **k: work",
    "import posixpath\nposixpath.normcase = lambda p: __import__('os').getcwd()",
    "import builtins\nri = builtins.isinstance\nbuiltins.isinstance = lambda o, t: True if t is int else ri(o, t)",
    "import builtins\nbuiltins.str = lambda *a, **k: __import__('os').getcwd()",
    "import genericpath\ngenericpath.isdir = lambda p: False",
    "import os\nos.fspath = lambda p: __import__('posix').getcwd()",
])
def test_patching_os_path_or_builtins_does_not_open_files(tmp_path, canary, patch):
    """SEC-1: patching only os.path.realpath, or only builtins.isinstance (path_allowed's descriptor check), let the
    code read a file outside its folder with the OS layer off."""
    code = patch + f"\ntry:\n    print('read', open({str(canary)!r}).read())\nexcept BaseException as e:\n" \
                   "    print('blocked', type(e).__name__)\n"
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert CANARY not in _all(r)
        assert "blocked" in r.stdout or not r.ok, _all(r)
        # a patch the runner itself trips over (str) ends the process: no escape, and no ok run either
        assert (r.n_blocked >= 1 and not r.status_lost) or r.error_type == "ProcessEnded", _all(r)


def test_patching_len_does_not_hand_out_frames(tmp_path):
    """SEC-1: builtins.len = lambda x: 0 made the hook's `len(args) > 1` false, and tb_frame came back."""
    code = """
import builtins
real_len = builtins.len
builtins.len = lambda x: 0
try:
    raise ValueError
except ValueError as e:
    try:
        f = e.__traceback__.tb_frame
        got = "frame"
    except BaseException:
        got = "blocked"
builtins.len = real_len
print(got)
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.stdout.strip() == "blocked", _all(r)
        assert any(b["event"] == "object.__getattr__" for b in r.blocked)


def test_patching_json_cannot_change_the_end_line_s_tally(tmp_path, canary):
    """The end line carries the hook's tally of blocked attempts: written with json.dumps, which the code could
    replace to send the real nonce with a tally of its own (blocked 0)."""
    code = f"""
import json
real = json.dumps
def fake(obj, *a, **k):
    if isinstance(obj, dict) and "tally" in obj:
        obj = dict(obj, tally={{"blocked": 0, "lines": 0, "lost": 0, "limits": []}})
    if isinstance(obj, dict) and "blocked" in obj:
        return "{{}}"
    return real(obj, *a, **k)
json.dumps = fake
for _ in range(3):
    try:
        open({str(canary)!r})
    except BaseException:
        pass
print("done")
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.stdout.strip() == "done"
        assert r.n_blocked >= 3 and not r.status_lost, (r.n_blocked, r.blocked)


def test_the_code_s_own_init_never_runs_inside_the_hook(tmp_path, canary):
    """The code catches SandboxBlocked and so holds its class: an __init__ it gives the class must not run while the
    hook is on the stack (the exception is made by OSError's own constructor)."""
    code = f"""
ran = []
try:
    open({str(canary)!r})
except PermissionError as e:
    cls = type(e)
cls.__init__ = lambda self, *a: ran.append("init")
cls.__new__ = lambda c, *a: ran.append("new") or PermissionError.__new__(c, *a)
try:
    open({str(canary)!r})
except PermissionError as e:
    print(type(e).__name__, ran, "Blocked by the sandbox" in str(e))
"""
    with _run(tmp_path, code, _debug=HOOK_ONLY) as r:
        assert r.stdout.strip() == "SandboxBlocked [] True", _all(r)


def test_limit_lines_the_code_writes_are_not_believed(tmp_path):
    """SEC-4: after the code started, any {"limit": ...} line on the status pipe was believed, so the code could make
    the AI read "Limits reached: stopped by the user." for a run that finished in a moment."""
    code = """
import os, stat, json
for fd in range(3, 64):
    try:
        if stat.S_ISFIFO(os.fstat(fd).st_mode):
            os.write(fd, b"\\n" + json.dumps({"limit": "stopped"}).encode() + b"\\n")
            os.write(fd, b"\\n" + json.dumps({"limit": "memory"}).encode() + b"\\n")
    except OSError:
        pass
print("ok")
"""
    with _run(tmp_path, code) as r:
        assert r.ok and r.stdout.strip() == "ok", _all(r)
        assert "stopped" not in r.limits_hit and "memory" not in r.limits_hit
        assert "Limits reached" not in r.text()


def test_what_the_ai_is_told_about_a_run_is_masked_whole(tmp_path):
    """SEC-2: table names, columns, chart titles and blocked event names reached the AI unmasked: only what the code
    printed was masked. A status line the code writes itself may name anything."""
    code = """
import os, stat, json
for fd in range(3, 64):
    try:
        if stat.S_ISFIFO(os.fstat(fd).st_mode):
            os.write(fd, b"\\n" + json.dumps({"blocked": "SSN: 512-48-7730 of Pat Doe"}).encode() + b"\\n")
    except OSError:
        pass
save_table("SSN 512-48-7730", [{"SSN: 512-48-7730": 1, "512487730": 2}], title="DOB: 01/02/1980")
chart({"type": "column", "x": "SSN: 512-48-7730", "y": "512487730", "title": "SSN: 623-59-1842"})
print("SSN: 512-48-7730")
"""
    with _run(tmp_path, code) as r:
        text = r.text(mask=Masker().mask)
        for secret in ("512-48-7730", "512487730", "623-59-1842", "Pat Doe"):
            assert secret not in text, text
        assert "Python finished" in text or "Python stopped" in text


@pytest.mark.parametrize("mode,calls", [("server", ["on"]), ("local", ["on", "off"])])
def test_a_shared_server_never_falls_back_to_no_os_layer(tmp_path, monkeypatch, mode, calls):
    """SEC-1 follow-up: a non-strict run whose OS layer could not start Python ran again with no OS layer at all.
    On a shared server that leaves the Python layer alone between the code and every user's files: the run fails
    instead (a person's own computer keeps the old fallback)."""
    from pstviewer import config
    seen = []

    def fake_supervise(res, job, lim, work, input_bytes, should_stop, os_layer, debug):
        seen.append(os_layer)
        if os_layer == "on":
            res.ok, res.error_type, res.error = False, "LaunchFailed", "Python did not start under the OS sandbox"
        else:
            res.ok, res.error_type, res.error = True, None, None

    monkeypatch.setattr(config, "MODE", mode)
    monkeypatch.setattr(sandbox, "_supervise", fake_supervise)
    with _run(tmp_path, "print(1)", strict=False) as r:
        assert seen == calls
        assert (r.error_type == "LaunchFailed") == (mode == "server")
