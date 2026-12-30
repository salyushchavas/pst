"""The OS layer of the Python sandbox (stage 3), as pure builders that can be checked on any machine: the Linux
seccomp-BPF program (run here through a small BPF interpreter against made-up system calls), the Landlock rules,
the macOS Seatbelt profile, and the Python layer's own file rule (path_allowed) and module list. Applying the Linux
layers needs a Linux kernel, which this machine is not; that is said in ask-progress.md."""

from __future__ import annotations

import os
import struct
import sys

import pytest

from pstviewer import sandboxos as O
from pstviewer import sandboxrun as R

PID = 4242


def bpf_run(prog, nr: int, arch: int, args=(0, 0, 0, 0, 0, 0)) -> int:
    """Interpret a classic-BPF seccomp program over one struct seccomp_data (nr, arch, ip, args[6])."""
    args = (list(args) + [0] * 6)[:6]
    data = struct.pack("<iIQ6Q", nr, arch, 0, *[a & 0xFFFFFFFFFFFFFFFF for a in args])
    pc, acc, steps = 0, 0, 0
    while True:
        steps += 1
        assert steps < 10_000 and 0 <= pc < len(prog), "the program ran off its end"
        code, jt, jf, k = prog[pc]
        if code == O.BPF_LD_W_ABS:
            assert k % 4 == 0 and k + 4 <= len(data)
            acc = struct.unpack_from("<I", data, k)[0]
            pc += 1
        elif code == O.BPF_RET_K:
            return k
        elif code in (O.BPF_JEQ_K, O.BPF_JGE_K, O.BPF_JSET_K):
            ok = acc == k if code == O.BPF_JEQ_K else acc >= k if code == O.BPF_JGE_K else bool(acc & k)
            pc += 1 + (jt if ok else jf)
        else:
            raise AssertionError(f"unknown opcode {code:#x}")


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_the_seccomp_program_allows_ordinary_calls_and_denies_escapes(arch):
    prog = O.seccomp_program(arch, PID)
    nr, me = O.SYSCALLS[arch], O.AUDIT_ARCH[arch]
    errno = O.RET_ERRNO | O.EPERM
    read = 0 if arch == "x86_64" else 63
    assert bpf_run(prog, read, me) == O.RET_ALLOW
    assert bpf_run(prog, 9999, me) == O.RET_ALLOW              # unknown numbers: the filter is a deny list
    for name in O.DENIED:
        if name in nr:
            assert bpf_run(prog, nr[name], me) == errno, name
    # sockets of every family, including AF_UNIX (1) and AF_INET (2)
    for family in (1, 2, 10, 16, 17):
        assert bpf_run(prog, nr["socket"], me, (family, 1, 0)) == errno
    # threads yes, processes no
    thread_flags = 0x3D0F00                                    # what glibc's pthread_create passes (has CLONE_THREAD)
    assert bpf_run(prog, nr["clone"], me, (thread_flags,)) == O.RET_ALLOW
    assert bpf_run(prog, nr["clone"], me, (17,)) == errno      # SIGCHLD only: fork()
    assert bpf_run(prog, nr["clone"], me, (0x10000000 | 17,)) == errno   # CLONE_NEWUSER
    assert bpf_run(prog, nr["clone3"], me) == O.RET_ERRNO | O.ENOSYS
    # signals only to itself
    for call in ("kill", "tgkill"):
        assert bpf_run(prog, nr[call], me, (PID, 9)) == O.RET_ALLOW
        assert bpf_run(prog, nr[call], me, (PID + 1, 9)) == errno
        assert bpf_run(prog, nr[call], me, (-1, 9)) == errno     # -1: every process the user owns
        assert bpf_run(prog, nr[call], me, (0, 9)) == errno      # 0: the whole process group
    # another architecture's calling convention kills the process
    other = O.AUDIT_ARCH["aarch64" if arch == "x86_64" else "x86_64"]
    assert bpf_run(prog, read, other) == O.RET_KILL_PROCESS
    if arch == "x86_64":
        assert bpf_run(prog, O.X32_BIT | nr["socket"], me) == O.RET_KILL_PROCESS
        assert bpf_run(prog, O.X32_BIT | read, me) == O.RET_KILL_PROCESS


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_the_seccomp_program_is_well_formed(arch):
    prog = O.seccomp_program(arch, PID)
    assert 10 < len(prog) < 4096
    assert prog[0] == (O.BPF_LD_W_ABS, 0, 0, O.OFF_ARCH) and prog[-1] == (O.BPF_RET_K, 0, 0, O.RET_ALLOW)
    for i, (code, jt, jf, k) in enumerate(prog):
        assert 0 <= jt < 256 and 0 <= jf < 256 and 0 <= k < 2 ** 32
        if code in (O.BPF_JEQ_K, O.BPF_JGE_K, O.BPF_JSET_K):
            assert i + 1 + max(jt, jf) < len(prog)             # every jump lands inside the program
    raw = O.pack_program(prog)
    assert len(raw) == 8 * len(prog)
    assert struct.unpack_from("=HBBI", raw, 8 * 3) == prog[3]
    nums = list(O.SYSCALLS[arch].values())
    assert len(nums) == len(set(nums))                         # no two names share a number
    assert O.SYSCALLS[arch]["execve"] == {"x86_64": 59, "aarch64": 221}[arch]
    assert O.SYSCALLS[arch]["socket"] == {"x86_64": 41, "aarch64": 198}[arch]
    assert O.SYSCALLS[arch]["clone"] == {"x86_64": 56, "aarch64": 220}[arch]
    with pytest.raises(ValueError):
        O.seccomp_program("mips", PID)


def test_landlock_rights_follow_the_abi():
    assert O.landlock_fs_mask(1) == (1 << 13) - 1
    assert O.landlock_fs_mask(2) & O.LL_FS["refer"] and not O.landlock_fs_mask(2) & O.LL_FS["truncate"]
    assert O.landlock_fs_mask(3) & O.LL_FS["truncate"] and not O.landlock_fs_mask(4) & O.LL_FS["ioctl_dev"]
    assert O.landlock_fs_mask(5) & O.LL_FS["ioctl_dev"]
    assert [len(O.ruleset_attr(a)) for a in (1, 2, 3, 4, 5, 6, 7)] == [8, 8, 8, 16, 16, 24, 24]
    assert struct.unpack("=QQ", O.ruleset_attr(4))[1] == O.LL_NET_ALL      # TCP bind and connect handled: denied
    rules = dict(O.landlock_rules(3, "/w", ["/py/lib"], ["/dev/null", "/dev/urandom"]))
    assert rules["/w"] & O.LL_FS["write_file"] and rules["/w"] & O.LL_FS["make_reg"]
    assert not rules["/w"] & (O.LL_FS["execute"] | O.LL_FS["make_char"] | O.LL_FS["make_block"])
    assert rules["/py/lib"] == O.LL_FS["read_file"] | O.LL_FS["read_dir"]
    assert rules["/dev/urandom"] == O.LL_FS["read_file"]
    assert rules["/dev/null"] == O.LL_FS["read_file"] | O.LL_FS["write_file"]
    assert all(r & ~O.landlock_fs_mask(3) == 0 for r in rules.values())


@pytest.mark.skipif(sys.platform == "win32", reason="the layers of Mac and Linux")
def test_the_seatbelt_profile_denies_by_default(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    lib = tmp_path / "lib"
    lib.mkdir()
    (tmp_path / "link").symlink_to(lib)
    prof = O.seatbelt_profile(str(work), [str(tmp_path / "link")], ["/dev/null"])
    real_work = os.path.realpath(work)
    assert prof.startswith("(version 1)\n(deny default)\n")
    assert f'(allow file-write* (subpath "{real_work}") (literal "/dev/null"))' in prof
    assert f'(subpath "{os.path.realpath(lib)}")' in prof              # the link's target is readable...
    assert f'(literal "{tmp_path / "link"}")' in prof                   # ...and the link itself can be looked up
    for rule in ("(deny network*)", "(deny process-fork)", "(deny process-exec*)"):
        assert rule in prof
    assert "(allow network" not in prof and "(allow process" not in prof and "mach-lookup" not in prof
    q = tmp_path / 'we"ird'
    q.mkdir()
    assert '\\"' in O.seatbelt_profile(str(q), [], [])
    with pytest.raises(ValueError):
        O.seatbelt_profile(str(tmp_path / "bad\nname"), [], [])


@pytest.mark.skipif(sys.platform == "win32", reason="the layers of Mac and Linux")
def test_lookup_paths_follows_every_link(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "real").mkdir()
    (tmp_path / "b").symlink_to(tmp_path / "a")
    (tmp_path / "c").symlink_to("b/real")
    visited, links = O.lookup_paths(str(tmp_path / "c"))
    assert {str(tmp_path / "c"), str(tmp_path / "b")} <= links
    assert str(tmp_path / "a" / "real") in {os.path.realpath(v) for v in visited}
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    O.lookup_paths(str(tmp_path / "loop"))                             # a loop ends


def test_expected_layer_by_platform():
    want = {"darwin": O.LAYER_MACOS}.get(sys.platform, "linux-seccomp+landlock" if sys.platform.startswith("linux")
                                          else O.LAYER_NONE)
    assert O.expected() == want


@pytest.mark.skipif(sys.platform == "win32", reason="the layers of Mac and Linux")
def test_the_file_rule_judges_where_a_path_really_goes(tmp_path):
    work = tmp_path / "work"
    (work / "sub").mkdir(parents=True)
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "mod.py").write_text("x = 1")
    secret = tmp_path / "secret.txt"
    secret.write_text("made-up")
    (work / "planted").symlink_to(secret)
    (work / "to_lib").symlink_to(lib / "mod.py")
    w, roots = os.path.normcase(os.path.realpath(work)), [os.path.normcase(os.path.realpath(lib))]
    files = frozenset({os.path.realpath(os.devnull)})

    def ok(p, write=False):
        return R.path_allowed(p, write, w, roots, files)

    assert ok("x.txt", True) and ok("sub/y", True) and ok(str(work / "sub"), True)
    assert not ok("planted") and not ok(str(work / "planted"))          # a link is judged by its target
    assert ok("to_lib") and not ok("to_lib", True)                       # the Python install: read only
    assert ok(str(lib / "mod.py")) and not ok(str(lib / "mod.py"), True)
    assert not ok("../secret.txt") and not ok(str(secret)) and not ok("/etc/passwd")
    assert not ok("sub/../../secret.txt") and ok("sub/../x", True)
    assert ok(os.devnull) and not ok(os.devnull + "x")
    assert ok(3) and ok(b"x.txt", True) and not ok(b"/etc/passwd")
    assert R.inside("/a/b", "/a") and R.inside("/a", "/a") and not R.inside("/ab", "/a")


def test_the_module_list():
    for name in ("ctypes", "ctypes.util", "_ctypes", "subprocess", "_posixsubprocess", "x._posixsubprocess",
                 "urllib.request", "http.client", "multiprocessing.pool", "concurrent.futures.process",
                 "resource", "pwd", "ssl", "_sqlite3", "sqlite3.dbapi2"):
        assert R._blocked_module(name), name
    for name in ("json", "urllib.parse", "socket", "concurrent.futures", "concurrent.futures.thread", "sqlite3",
                 "sqlite3.dump", "email.utils", "statistics", "xml.dom.minidom"):
        assert not R._blocked_module(name), name
    assert set(R.PRELOAD).isdisjoint({m for m in R.PRELOAD if R._blocked_module(m)})


# ------------------------------------------------------------------------------------------------ verifier round 1

@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_calls_that_name_a_process_are_allowed_only_for_this_one(arch):
    """F5: setpriority, sched_setaffinity and the rest take any pid, so the code could slow or pin the server;
    prlimit64 could shrink its limits. They pass only for 0 / this pid (setpriority and ioprio_set also only for a
    process, not a process group or a user)."""
    prog = O.seccomp_program(arch, PID)
    nr, me = O.SYSCALLS[arch], O.AUDIT_ARCH[arch]
    errno = O.RET_ERRNO | O.EPERM
    for call in ("sched_setaffinity", "sched_setscheduler", "sched_setparam", "sched_setattr", "prlimit64",
                 "migrate_pages", "move_pages"):
        assert bpf_run(prog, nr[call], me, (0, 1)) == O.RET_ALLOW, call
        assert bpf_run(prog, nr[call], me, (PID, 1)) == O.RET_ALLOW, call
        assert bpf_run(prog, nr[call], me, (PID - 1, 1)) == errno, call      # the parent
        assert bpf_run(prog, nr[call], me, (1, 1)) == errno, call
    sp = nr["setpriority"]
    assert bpf_run(prog, sp, me, (O.PRIO_PROCESS, 0, 10)) == O.RET_ALLOW           # nice itself
    assert bpf_run(prog, sp, me, (O.PRIO_PROCESS, PID, 10)) == O.RET_ALLOW
    assert bpf_run(prog, sp, me, (O.PRIO_PROCESS, PID - 1, 19)) == errno
    assert bpf_run(prog, sp, me, (1, 0, 19)) == errno                               # PRIO_PGRP: its group
    assert bpf_run(prog, sp, me, (2, 0, 19)) == errno                               # PRIO_USER: every process
    io = nr["ioprio_set"]
    assert bpf_run(prog, io, me, (O.IOPRIO_WHO_PROCESS, 0, 0)) == O.RET_ALLOW
    assert bpf_run(prog, io, me, (O.IOPRIO_WHO_PROCESS, PID - 1, 0)) == errno
    assert bpf_run(prog, io, me, (3, 0, 0)) == errno                                # IOPRIO_WHO_USER
    assert bpf_run(prog, nr["kcmp"], me, (PID - 1, PID, 0)) == errno


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_execve_is_left_to_landlock_and_execveat_is_denied(arch):
    """F2's fix execs the interpreter once with the filter in force, so execve cannot be denied by seccomp (which
    cannot read the path); Landlock lets only the interpreter and its loader run."""
    prog = O.seccomp_program(arch, PID)
    nr, me = O.SYSCALLS[arch], O.AUDIT_ARCH[arch]
    assert bpf_run(prog, nr["execve"], me) == O.RET_ALLOW
    assert bpf_run(prog, nr["execveat"], me) == O.RET_ERRNO | O.EPERM
    assert "execve" not in O.DENIED


def test_landlock_runs_only_the_listed_programs():
    rules = O.landlock_rules(3, "/w", ["/py/lib"], ["/dev/null"], ["/py/bin/python3.12", "/lib/ld-linux.so.2"])
    d = dict(rules)
    assert d["/py/bin/python3.12"] == O.LL_FS["read_file"] | O.LL_FS["execute"]
    assert d["/lib/ld-linux.so.2"] == O.LL_FS["read_file"] | O.LL_FS["execute"]
    assert all(not r & O.LL_FS["execute"] for p, r in rules if p not in ("/py/bin/python3.12", "/lib/ld-linux.so.2"))
    assert O.landlock_fs_mask(3) & O.LL_FS["execute"]                   # execute is handled: denied elsewhere


def _elf(bits: int, interp: bytes | None, big: bool = False) -> bytes:
    """A minimal ELF header with program headers (PT_LOAD, then PT_INTERP when given)."""
    e = ">" if big else "<"
    if bits == 64:
        ehsize, phentsize = 64, 56
        phdrs = [(1, 0, 0)] + ([(3, 64 + 2 * phentsize, len(interp))] if interp is not None else [])
        head = b"\x7fELF" + bytes([2, 2 if big else 1, 1]) + bytes(9)
        head += struct.pack(e + "HHIQQQIHHHHHH", 2, 62, 1, 0, ehsize, 0, 0, ehsize, phentsize, len(phdrs), 0, 0, 0)
        ph = b"".join(struct.pack(e + "IIQQQQQQ", t, 0, off, 0, 0, size, size, 8) for t, off, size in phdrs)
    else:
        ehsize, phentsize = 52, 32
        phdrs = [(1, 0, 0)] + ([(3, 52 + 2 * phentsize, len(interp))] if interp is not None else [])
        head = b"\x7fELF" + bytes([1, 2 if big else 1, 1]) + bytes(9)
        head += struct.pack(e + "HHIIIIIHHHHHH", 2, 3, 1, 0, ehsize, 0, 0, ehsize, phentsize, len(phdrs), 0, 0, 0)
        ph = b"".join(struct.pack(e + "IIIIIIII", t, off, 0, 0, size, size, 0, 4) for t, off, size in phdrs)
    data = head + ph
    if len(phdrs) == 1:
        ph += struct.pack(e + ("IIQQQQQQ" if bits == 64 else "IIIIIIII"), *([0] * 8))
        data = head + ph
    return data + (interp or b"")


def test_the_program_loader_is_read_from_the_elf_header():
    loader = b"/lib64/ld-linux-x86-64.so.2\x00"
    assert O.elf_interpreter(_elf(64, loader)) == "/lib64/ld-linux-x86-64.so.2"
    assert O.elf_interpreter(_elf(32, b"/lib/ld-linux.so.2\x00")) == "/lib/ld-linux.so.2"
    assert O.elf_interpreter(_elf(64, loader, big=True)) == "/lib64/ld-linux-x86-64.so.2"
    assert O.elf_interpreter(_elf(64, None)) is None                    # a static program names no loader
    assert O.elf_interpreter(_elf(64, b"relative.so\x00")) is None
    assert O.elf_interpreter(b"\xcf\xfa\xed\xfe" + bytes(60)) is None   # Mach-O
    assert O.elf_interpreter(_elf(64, loader)[:70]) is None             # cut short: never read past the end
    assert O.elf_interpreter(b"") is None


@pytest.mark.skipif(sys.platform == "win32", reason="the layers of Mac and Linux")
def test_the_seatbelt_profile_for_sandbox_exec_runs_only_the_interpreter(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    exe = os.path.realpath(sys.executable)
    prof = O.seatbelt_profile(str(work), [os.path.dirname(exe)], ["/dev/null"], [exe])
    assert f'(allow process-exec (literal "{exe}"))' in prof
    assert '(allow file-read-data (literal "/"))' in prof
    assert "(deny process-exec*)" not in prof and "(allow process-fork" not in prof and "(deny process-fork)" in prof
    assert prof.count("(allow process-exec") == 1 and "process-exec*" not in prof
    cmd = O.macos_command(str(work), [os.path.dirname(exe)], ["/dev/null"], exe, ["-c", "pass"])
    assert cmd[:2] == [O.SANDBOX_EXEC, "-p"] and cmd[3:] == [exe, "-c", "pass"]


def test_the_child_boot_loads_the_package_from_its_own_folder():
    """The OS layer does not open the folder above the package, so the boot never lists it (sys.path is not used
    to find pstviewer)."""
    for boot in (O.RUN_BOOT, O.LAUNCH_BOOT):
        assert "sys.path" not in boot and "spec_from_file_location('pstviewer'" in boot
