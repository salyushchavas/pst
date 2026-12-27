"""The operating-system layer of the Python sandbox (sandbox.py): rules the kernel enforces on the sandbox's child
process, so that they hold even if the code inside gets past the Python-level checks (an audit hook is a check
inside the same process, not a wall).

The layer is in force before the sandbox's Python starts, and nothing of it is left in that Python: ctypes is never
loaded there. (Once loaded, its C types stay reachable through object.__subclasses__() even after the module is
dropped, and subclassing them reads and writes any memory without a single audited call.)

- macOS: the parent starts the child as `/usr/bin/sandbox-exec -p PROFILE python ...` (macos_command). The profile
  denies everything by default; allowed are reads of the working folder, the Python installation, the system
  libraries and the time zone data (and the path lookups that reach them), the listing of "/" (the loader reads
  it while Python starts), writes inside the working folder, and running the interpreter itself; nothing else: no
  network, no fork, no other program, no other file.
- Linux: the parent starts a small launcher (`launch`, the same interpreter) that applies no_new_privs, Landlock
  (when the kernel has it) and a seccomp-BPF filter to itself and then execs the interpreter on the runner, so the
  runner's process image never held ctypes. Landlock: read-only beneath the Python, system library and time zone
  folders, read-write beneath the working folder, execute only the interpreter and its program loader, nothing
  else; on ABI 4+ no TCP, on ABI 6+ no signals or abstract sockets outside the process. Seccomp: no sockets, no
  fork (clone only with CLONE_THREAD, so threads still work; clone3 answers ENOSYS so the C library falls back to
  clone), no ptrace, mount, bpf, namespaces, kernel modules, keyrings, io_uring, pidfds; signals, priorities, CPU
  affinity, scheduling and resource limits only for the process itself; a call from another architecture or the
  x32 ABI kills the process. execve stays allowed (the launcher needs it once; seccomp cannot tell one path from
  another), but Landlock lets it run only the interpreter, no_new_privs keeps it from gaining anything, and the
  Python layers block it for the code.
- Windows and anything else: no OS layer here (the child still has every other layer). PSTV_SANDBOX_STRICT refuses
  to run without one, and also without a file layer (Linux without Landlock: file_isolated).

The profile text, the BPF program and the Landlock rules are built by pure functions (seatbelt_profile,
seccomp_program, landlock_rules, elf_interpreter), so they can be checked on any machine; only the Linux launcher
talks to the kernel and needs ctypes."""

from __future__ import annotations

import json
import os
import struct
import sys

LAYER_NONE = "none"
LAYER_MACOS = "macos-seatbelt"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# ------------------------------------------------------------------------------------------------ path lookups


def lookup_paths(path: str, limit: int = 40) -> tuple[set[str], set[str]]:
    """(every directory or file the kernel visits while resolving `path`, the symlinks among them). Seatbelt checks
    the lookup of each symlink on the way (/usr/share/zoneinfo -> /var/db/... -> /private/var/db/...), not only the
    final file, so a rule for the real folder alone is not enough."""
    visited: set[str] = {"/"}
    links: set[str] = set()

    def walk(p: str, depth: int) -> str:
        cur = "/"
        for part in [x for x in p.split("/") if x]:
            nxt = os.path.join(cur, part)
            visited.add(nxt)
            if depth < limit and os.path.islink(nxt):
                links.add(nxt)
                try:
                    target = os.readlink(nxt)
                except OSError:
                    cur = nxt
                    continue
                target = target if target.startswith("/") else os.path.join(cur, target)
                cur = walk(os.path.normpath(target), depth + 1)
            else:
                cur = nxt
        return cur

    walk(os.path.abspath(path), 0)
    return visited, links


def _sb_quote(s: str) -> str:
    if any(c in s for c in "\n\r\0"):
        raise ValueError("a path with a line break cannot be put in a sandbox profile")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def seatbelt_profile(work: str, read_roots: list[str], read_files: list[str] = (),
                     exec_files: list[str] = ()) -> str:
    """The Seatbelt (SBPL) profile for one run. work: the only writable folder (also readable). read_roots: folders
    readable with everything beneath them (the Python installation, time zone data, system libraries). read_files:
    single readable files (/dev/null, /dev/urandom). exec_files: the programs the process may exec (the interpreter
    sandbox-exec starts); with them, the listing of "/" is readable too (the loader reads it while the program
    starts) and no other program can be run (deny default)."""
    work = os.path.realpath(work)
    real_roots = sorted({os.path.realpath(r) for r in read_roots if r})
    visited: set[str] = set()
    links: set[str] = set()
    for p in [work, *read_roots, *read_files, *exec_files]:
        v, l = lookup_paths(p)
        visited |= v
        links |= l
    sub = " ".join(f"(subpath {_sb_quote(r)})" for r in [work, *real_roots])
    exe = " ".join(f"(subpath {_sb_quote(r)})" for r in real_roots) or '(literal "/")'
    files = " ".join(f"(literal {_sb_quote(os.path.realpath(f))})" for f in read_files)
    lines = [
        "(version 1)",
        "(deny default)",
        f"(allow file-read* {sub} {files})".replace("  ", " "),
        f"(allow file-map-executable {exe})",
    ]
    if links:
        lines.append("(allow file-read* " + " ".join(f"(literal {_sb_quote(x)})" for x in sorted(links)) + ")")
    lines += [
        "(allow file-read-metadata " + " ".join(f"(literal {_sb_quote(x)})" for x in sorted(visited)) + ")",
        f"(allow file-write* (subpath {_sb_quote(work)}) (literal \"/dev/null\"))",
        "(allow sysctl-read)",
        "(allow signal (target self))",
        "(deny network*)",
        "(deny process-fork)",
    ]
    if exec_files:
        progs = sorted({os.path.realpath(f) for f in exec_files})
        lines += ['(allow file-read-data (literal "/"))',
                  "(allow process-exec " + " ".join(f"(literal {_sb_quote(x)})" for x in progs) + ")"]
    else:
        lines.append("(deny process-exec*)")
    return "\n".join(lines) + "\n"


def macos_available() -> bool:
    return sys.platform == "darwin" and os.access(SANDBOX_EXEC, os.X_OK)


def macos_command(work: str, read_roots: list[str], read_files: list[str], exe: str, argv: list[str]) -> list[str]:
    """The command that starts `exe argv...` under this run's Seatbelt profile (sandbox-exec applies the profile and
    then execs the program, so the profile is in force from the program's first instruction)."""
    exe = os.path.realpath(exe)
    profile = seatbelt_profile(work, list(read_roots) + ["/usr/lib", "/System/Library"], read_files, [exe])
    return [SANDBOX_EXEC, "-p", profile, exe, *argv]


def file_isolated(layer: str) -> bool:
    """Whether this OS layer keeps files and the network out of reach on its own: on Linux both halves (seccomp alone leaves the files,
    an old Landlock alone the network)."""
    return layer == LAYER_MACOS or "landlock" in str(layer) and "seccomp" in str(layer)


# ------------------------------------------------------------------------------------------------ Linux: seccomp

AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
X32_BIT = 0x40000000

# BPF opcodes (linux/filter.h)
BPF_LD_W_ABS = 0x20        # A = 32 bits at offset k of seccomp_data
BPF_JEQ_K = 0x15
BPF_JGE_K = 0x35
BPF_JSET_K = 0x45
BPF_RET_K = 0x06

RET_KILL_PROCESS = 0x80000000
RET_ERRNO = 0x00050000
RET_ALLOW = 0x7FFF0000
EPERM = 1
ENOSYS = 38
CLONE_THREAD = 0x00010000

OFF_NR = 0
OFF_ARCH = 4
OFF_ARG0_LO = 16           # args[0], low 32 bits (little-endian: x86_64 and aarch64)
OFF_ARG1_LO = 24           # args[1], low 32 bits (the kernel reads a pid or a which as 32 bits too)

SYSCALLS = {
    "x86_64": {
        "socket": 41, "socketpair": 53, "clone": 56, "fork": 57, "vfork": 58, "execve": 59, "kill": 62,
        "ptrace": 101, "rt_sigqueueinfo": 129, "mknod": 133, "uselib": 134, "personality": 135,
        "pivot_root": 155, "chroot": 161, "acct": 163, "mount": 165, "umount2": 166, "swapon": 167,
        "swapoff": 168, "reboot": 169, "init_module": 175, "delete_module": 176, "quotactl": 179, "tkill": 200,
        "tgkill": 234, "kexec_load": 246, "add_key": 248, "request_key": 249, "keyctl": 250, "mknodat": 259,
        "unshare": 272, "rt_tgsigqueueinfo": 297, "perf_event_open": 298, "fanotify_init": 300,
        "name_to_handle_at": 303, "open_by_handle_at": 304, "setns": 308, "process_vm_readv": 310,
        "process_vm_writev": 311, "finit_module": 313, "seccomp": 317, "kexec_file_load": 320, "bpf": 321,
        "execveat": 322, "userfaultfd": 323, "pidfd_send_signal": 424, "io_uring_setup": 425,
        "io_uring_enter": 426, "io_uring_register": 427, "open_tree": 428, "move_mount": 429, "fsopen": 430,
        "fsconfig": 431, "fsmount": 432, "fspick": 433, "pidfd_open": 434, "clone3": 435, "pidfd_getfd": 438,
        "mount_setattr": 442, "landlock_create_ruleset": 444, "landlock_add_rule": 445,
        "landlock_restrict_self": 446, "setpriority": 141, "sched_setparam": 142, "sched_setscheduler": 144,
        "sched_setaffinity": 203, "ioprio_set": 251, "migrate_pages": 256, "move_pages": 279, "prlimit64": 302,
        "kcmp": 312, "sched_setattr": 314,
    },
    "aarch64": {
        "mknodat": 33, "umount2": 39, "mount": 40, "pivot_root": 41, "chroot": 51, "quotactl": 60, "acct": 89,
        "personality": 92, "unshare": 97, "kexec_load": 104, "init_module": 105, "delete_module": 106,
        "ptrace": 117, "kill": 129, "tkill": 130, "tgkill": 131, "rt_sigqueueinfo": 138, "reboot": 142,
        "socket": 198, "socketpair": 199, "add_key": 217, "request_key": 218, "keyctl": 219, "clone": 220,
        "execve": 221, "swapon": 224, "swapoff": 225, "rt_tgsigqueueinfo": 240, "perf_event_open": 241,
        "fanotify_init": 262, "name_to_handle_at": 264, "open_by_handle_at": 265, "setns": 268,
        "process_vm_readv": 270, "process_vm_writev": 271, "finit_module": 273, "seccomp": 277, "bpf": 280,
        "execveat": 281, "userfaultfd": 282, "kexec_file_load": 294, "pidfd_send_signal": 424,
        "io_uring_setup": 425, "io_uring_enter": 426, "io_uring_register": 427, "open_tree": 428,
        "move_mount": 429, "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433, "pidfd_open": 434,
        "clone3": 435, "pidfd_getfd": 438, "mount_setattr": 442, "landlock_create_ruleset": 444,
        "landlock_add_rule": 445, "landlock_restrict_self": 446, "ioprio_set": 30, "sched_setparam": 118,
        "sched_setscheduler": 119, "sched_setaffinity": 122, "setpriority": 140, "migrate_pages": 238,
        "move_pages": 239, "prlimit64": 261, "kcmp": 272, "sched_setattr": 274,
    },
}

# Denied outright (EPERM). Python itself needs none of these once it has started. execve is not here: the launcher
# execs the interpreter once with the filter already in force (Landlock then allows running nothing else).
DENIED = (
    "socket", "socketpair", "execveat", "fork", "vfork", "ptrace", "mount", "umount2", "bpf", "unshare",
    "setns", "pivot_root", "chroot", "kexec_load", "kexec_file_load", "init_module", "finit_module",
    "delete_module", "keyctl", "add_key", "request_key", "perf_event_open", "userfaultfd", "process_vm_readv",
    "process_vm_writev", "open_by_handle_at", "name_to_handle_at", "io_uring_setup", "io_uring_enter",
    "io_uring_register", "pidfd_open", "pidfd_send_signal", "pidfd_getfd", "tkill", "rt_sigqueueinfo",
    "rt_tgsigqueueinfo", "mknod", "mknodat", "swapon", "swapoff", "reboot", "acct", "quotactl", "personality",
    "fanotify_init", "mount_setattr", "move_mount", "open_tree", "fsopen", "fsconfig", "fsmount", "fspick",
    "uselib", "kcmp",
)
SELF_ONLY = ("kill", "tgkill")      # signals: only to this process (arg 0 is the pid / thread group id)
# Calls that name a process in an argument: allowed only for this process (0 or its own pid), so the code cannot
# lower the server's priority, pin it to one CPU or shrink its limits. (name, argument checks): each check is
# (offset of a 32-bit argument, the values it may have; None stands for "this process's pid").
PRIO_PROCESS = 0
IOPRIO_WHO_PROCESS = 1
ARG_RULES = (
    ("setpriority", ((OFF_ARG0_LO, (PRIO_PROCESS,)), (OFF_ARG1_LO, (0, None)))),
    ("ioprio_set", ((OFF_ARG0_LO, (IOPRIO_WHO_PROCESS,)), (OFF_ARG1_LO, (0, None)))),
    ("sched_setaffinity", ((OFF_ARG0_LO, (0, None)),)),
    ("sched_setscheduler", ((OFF_ARG0_LO, (0, None)),)),
    ("sched_setparam", ((OFF_ARG0_LO, (0, None)),)),
    ("sched_setattr", ((OFF_ARG0_LO, (0, None)),)),
    ("prlimit64", ((OFF_ARG0_LO, (0, None)),)),
    ("migrate_pages", ((OFF_ARG0_LO, (0, None)),)),
    ("move_pages", ((OFF_ARG0_LO, (0, None)),)),
)


def _stmt(code: int, k: int) -> tuple[int, int, int, int]:
    return (code, 0, 0, k & 0xFFFFFFFF)


def _jump(code: int, k: int, jt: int, jf: int) -> tuple[int, int, int, int]:
    return (code, jt, jf, k & 0xFFFFFFFF)


def seccomp_program(arch: str, pid: int) -> list[tuple[int, int, int, int]]:
    """The seccomp-BPF filter for `arch` ("x86_64" | "aarch64") as (code, jt, jf, k) instructions. Every check is a
    short forward jump, so no offset can overflow BPF's 8-bit jumps however long the list grows. pid: the child's own
    pid, the only target kill/tgkill may name."""
    if arch not in SYSCALLS:
        raise ValueError(f"no seccomp table for {arch}")
    nr = SYSCALLS[arch]
    errno = RET_ERRNO | EPERM
    prog = [
        _stmt(BPF_LD_W_ABS, OFF_ARCH),
        _jump(BPF_JEQ_K, AUDIT_ARCH[arch], 1, 0),
        _stmt(BPF_RET_K, RET_KILL_PROCESS),          # another architecture's calling convention: never allowed
        _stmt(BPF_LD_W_ABS, OFF_NR),
    ]
    if arch == "x86_64":
        prog += [_jump(BPF_JGE_K, X32_BIT, 0, 1), _stmt(BPF_RET_K, RET_KILL_PROCESS)]
    for name in DENIED:
        if name in nr:
            prog += [_jump(BPF_JEQ_K, nr[name], 0, 1), _stmt(BPF_RET_K, errno)]
    # clone3 cannot be filtered by its flags (they are in memory): ENOSYS makes glibc fall back to clone
    prog += [_jump(BPF_JEQ_K, nr["clone3"], 0, 1), _stmt(BPF_RET_K, RET_ERRNO | ENOSYS)]
    # clone: threads only
    prog += [_jump(BPF_JEQ_K, nr["clone"], 0, 4), _stmt(BPF_LD_W_ABS, OFF_ARG0_LO),
             _jump(BPF_JSET_K, CLONE_THREAD, 0, 1), _stmt(BPF_RET_K, RET_ALLOW), _stmt(BPF_RET_K, errno)]
    for name in SELF_ONLY:
        prog += [_jump(BPF_JEQ_K, nr[name], 0, 4), _stmt(BPF_LD_W_ABS, OFF_ARG0_LO),
                 _jump(BPF_JEQ_K, pid, 0, 1), _stmt(BPF_RET_K, RET_ALLOW), _stmt(BPF_RET_K, errno)]
    for name, checks in ARG_RULES:
        prog += _arg_rule(nr[name], checks, pid, errno)
    prog.append(_stmt(BPF_RET_K, RET_ALLOW))
    if len(prog) > 4096:                            # BPF_MAXINSNS
        raise ValueError("seccomp program too long")
    return prog


def _arg_rule(number: int, checks, pid: int, errno: int) -> list[tuple[int, int, int, int]]:
    """One call allowed only when every checked argument has one of its values: the call's number, then per check
    a load and one jump per value (a match goes on to the next check, no match falls through to the refusal), then
    allow. Every jump is short and forward."""
    body: list[tuple[int, int, int, int]] = []
    for off, values in checks:
        vals = [pid if v is None else v for v in values]
        body.append(_stmt(BPF_LD_W_ABS, off))
        for i, v in enumerate(vals):
            # a match skips the remaining value tests and the refusal that follows them
            body.append(_jump(BPF_JEQ_K, v, len(vals) - i, 0))
        body.append(_stmt(BPF_RET_K, errno))
    body.append(_stmt(BPF_RET_K, RET_ALLOW))
    return [_jump(BPF_JEQ_K, number, 0, len(body))] + body


def pack_program(prog: list[tuple[int, int, int, int]]) -> bytes:
    """struct sock_filter[] as the kernel reads it: u16 code, u8 jt, u8 jf, u32 k (native byte order)."""
    return b"".join(struct.pack("=HBBI", c, jt, jf, k) for c, jt, jf, k in prog)


def linux_arch() -> str:
    m = os.uname().machine.lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(m, m)


# ------------------------------------------------------------------------------------------------ Linux: Landlock

LL_CREATE_RULESET_VERSION = 1
LL_RULE_PATH_BENEATH = 1
LL_FS = {
    "execute": 1 << 0, "write_file": 1 << 1, "read_file": 1 << 2, "read_dir": 1 << 3, "remove_dir": 1 << 4,
    "remove_file": 1 << 5, "make_char": 1 << 6, "make_dir": 1 << 7, "make_reg": 1 << 8, "make_sock": 1 << 9,
    "make_fifo": 1 << 10, "make_block": 1 << 11, "make_sym": 1 << 12, "refer": 1 << 13, "truncate": 1 << 14,
    "ioctl_dev": 1 << 15,
}
LL_FILE_ONLY = LL_FS["execute"] | LL_FS["write_file"] | LL_FS["read_file"] | LL_FS["truncate"] | LL_FS["ioctl_dev"]
LL_NET_ALL = (1 << 0) | (1 << 1)                 # bind_tcp, connect_tcp (ABI 4)
LL_SCOPE_ALL = (1 << 0) | (1 << 1)               # abstract unix sockets, signals (ABI 6)


def landlock_fs_mask(abi: int) -> int:
    """Every file-system right the kernel's Landlock ABI knows: all of them are handled (denied unless a rule
    grants them)."""
    mask = (1 << 13) - 1
    if abi >= 2:
        mask |= LL_FS["refer"]
    if abi >= 3:
        mask |= LL_FS["truncate"]
    if abi >= 5:
        mask |= LL_FS["ioctl_dev"]
    return mask


def landlock_rules(abi: int, work: str, read_roots: list[str], read_files: list[str],
                   exec_files: list[str] = ()) -> list[tuple[str, int]]:
    """(path, rights) rules: everything handled beneath the working folder (except running files and making
    devices), reading beneath the read-only folders and of the read-only files, and reading and running the
    exec_files (the interpreter and its program loader: the launcher's one exec needs both rights on each; nothing
    else can be run). Directory rights are refused by the kernel on a file, so files get file rights only."""
    handled = landlock_fs_mask(abi)
    read = LL_FS["read_file"] | LL_FS["read_dir"]
    rules = [(work, handled & ~LL_FS["execute"] & ~LL_FS["make_char"] & ~LL_FS["make_block"])]
    rules += [(r, read) for r in read_roots]
    rules += [(f, LL_FS["read_file"] | (LL_FS["write_file"] if f == "/dev/null" else 0)) for f in read_files]
    rules += [(f, LL_FS["read_file"] | LL_FS["execute"]) for f in exec_files]
    return rules


def elf_interpreter(data: bytes) -> str | None:
    """The program loader an ELF executable names (its PT_INTERP, e.g. /lib64/ld-linux-x86-64.so.2), read from the
    file's first bytes; None for a static program or anything that is not ELF. The kernel opens that loader for
    execution too, so Landlock must let it run."""
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] not in (1, 2) or data[5] not in (1, 2):
        return None
    e = "<" if data[5] == 1 else ">"
    try:
        if data[4] == 2:
            phoff, = struct.unpack_from(e + "Q", data, 32)
            phentsize, phnum = struct.unpack_from(e + "HH", data, 54)
            fields = (e + "I", 0, e + "Q", 8, e + "Q", 32)
        else:
            phoff, = struct.unpack_from(e + "I", data, 28)
            phentsize, phnum = struct.unpack_from(e + "HH", data, 42)
            fields = (e + "I", 0, e + "I", 4, e + "I", 16)
        for i in range(min(phnum, 256)):
            at = phoff + i * phentsize
            if at + phentsize > len(data):
                return None
            p_type, = struct.unpack_from(fields[0], data, at + fields[1])
            if p_type == 3:                                     # PT_INTERP
                off, = struct.unpack_from(fields[2], data, at + fields[3])
                size, = struct.unpack_from(fields[4], data, at + fields[5])
                if off + size > len(data) or not 1 < size <= 4096:
                    return None
                path = data[off:off + size].split(b"\0", 1)[0].decode("utf-8", "replace")
                return path if path.startswith("/") else None
    except struct.error:
        return None
    return None


def ruleset_attr(abi: int) -> bytes:
    """struct landlock_ruleset_attr, as long as this ABI reads it."""
    fs = landlock_fs_mask(abi)
    if abi >= 6:
        return struct.pack("=QQQ", fs, LL_NET_ALL, LL_SCOPE_ALL)
    if abi >= 4:
        return struct.pack("=QQ", fs, LL_NET_ALL)
    return struct.pack("=Q", fs)


def _libc():
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    libc.prctl.restype = ctypes.c_int
    return ctypes, libc


def _landlock(work: str, read_roots: list[str], read_files: list[str], exec_files: list[str]) -> int:
    """Restrict this process with Landlock. Returns the ABI used; 0 when the kernel has none (or refuses it)."""
    ctypes, libc = _libc()
    abi = libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint32(LL_CREATE_RULESET_VERSION))
    if abi < 1:
        return 0
    attr = ctypes.create_string_buffer(ruleset_attr(abi))
    rfd = libc.syscall(ctypes.c_long(444), attr, ctypes.c_size_t(len(attr.raw)), ctypes.c_uint32(0))
    if rfd < 0:
        return 0
    try:
        for path, rights in landlock_rules(abi, work, read_roots, read_files, exec_files):
            try:
                pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue                      # a folder this machine does not have: nothing to allow there
            try:
                if not os.path.isdir(path):
                    rights &= LL_FILE_ONLY
                rule = ctypes.create_string_buffer(struct.pack("=Qi", rights, pfd))
                if libc.syscall(ctypes.c_long(445), ctypes.c_int(rfd), ctypes.c_int(LL_RULE_PATH_BENEATH), rule,
                                ctypes.c_uint32(0)) != 0:
                    kind = "folder" if os.path.isdir(path) else "file"
                    raise OSError(ctypes.get_errno(), f"landlock_add_rule failed for a {kind}")
            finally:
                os.close(pfd)
        if libc.syscall(ctypes.c_long(446), ctypes.c_int(rfd), ctypes.c_uint32(0)) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
    finally:
        os.close(rfd)
    return abi


def _no_new_privs() -> None:
    ctypes, libc = _libc()
    if libc.prctl(38, 1, 0, 0, 0) != 0:          # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS failed")


def _seccomp(arch: str) -> None:
    ctypes, libc = _libc()
    prog = seccomp_program(arch, os.getpid())
    raw = ctypes.create_string_buffer(pack_program(prog))

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    fprog = SockFprog(len(prog), ctypes.cast(raw, ctypes.c_void_p))
    nr = SYSCALLS[arch]["seccomp"]
    # SECCOMP_SET_MODE_FILTER with TSYNC: every thread of the process gets the filter (there is one thread here)
    if libc.syscall(ctypes.c_long(nr), ctypes.c_uint(1), ctypes.c_uint(1), ctypes.byref(fprog)) != 0:
        if libc.prctl(22, 2, ctypes.byref(fprog), 0, 0) != 0:     # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
            raise OSError(ctypes.get_errno(), "seccomp filter refused")


def _apply_linux(work: str, read_roots: list[str], read_files: list[str],
                 exec_files: list[str]) -> tuple[str, list[str]]:
    notes: list[str] = []
    arch = linux_arch()
    if arch not in SYSCALLS:
        return LAYER_NONE, [f"no seccomp table for this machine type ({arch})"]
    _no_new_privs()
    parts: list[str] = []
    try:
        abi = _landlock(work, read_roots, read_files, exec_files)
        if abi:
            parts.append(f"landlock{abi}")
        else:
            notes.append("Landlock is not available (the kernel or the container's policy): files are guarded by "
                         "the Python layer only")
    except OSError as exc:
        notes.append(f"Landlock not applied ({exc.strerror or exc})")
    try:
        _seccomp(arch)
        parts.insert(0, "seccomp")
    except OSError as exc:
        notes.append(f"seccomp not applied ({exc.strerror or exc})")
    return ("linux-" + "+".join(parts)) if parts else LAYER_NONE, notes


# ------------------------------------------------------------------------------------------------ roots

LINUX_LIB_DIRS = ("/lib", "/lib64", "/usr/lib", "/usr/lib64", "/usr/local/lib")
LINUX_LIB_FILES = ("/etc/ld.so.cache",)


def _real(paths) -> list[str]:
    """Each existing path as given and as its real path: the profile needs the path as given to allow the lookups
    along its links (/usr/share/zoneinfo -> /var/db/...), and both name the same files."""
    paths = [p for p in paths if p and os.path.exists(p)]
    return sorted(set(paths) | {os.path.realpath(p) for p in paths})


def tz_roots() -> list[str]:
    try:
        import zoneinfo
        return _real(p for p in zoneinfo.TZPATH if os.path.isdir(p))
    except Exception:
        return []


def device_files() -> list[str]:
    return _real((os.devnull, "/dev/urandom", "/dev/random"))


def interpreter() -> str:
    """The interpreter the child runs: the real file behind sys.executable (a venv's link would make the child a
    venv Python, which reads pyvenv.cfg from a folder the OS layer does not open)."""
    return os.path.realpath(sys.executable)


def profile_roots(pkg_dir: str) -> list[str]:
    """Folders the child's Python reads, as the PARENT sees them (for the macOS profile, written before the child
    exists): the whole installation the interpreter belongs to (program, standard library, compiled modules), this
    package, the time zone data."""
    paths = [sys.base_prefix, os.path.dirname(os.__file__), os.path.dirname(interpreter()), pkg_dir]
    return _real([p for p in paths if p and os.path.isdir(p)] + tz_roots())


def linux_roots(pkg_dir: str) -> tuple[list[str], list[str]]:
    """(folders, files) the runner reads on Linux, seen from the launcher (the same interpreter and flags as the
    runner): its sys.path, the standard library, this package, time zone data, the system library folders and the
    loader cache (the exec'd interpreter loads its shared libraries again), and the installation's own lib folder
    (python-build-standalone keeps libpython there)."""
    dirs = [p for p in sys.path if p and os.path.isdir(p)] + [os.path.dirname(os.__file__), pkg_dir,
                                                              os.path.join(sys.base_prefix, "lib")]
    dirs += list(LINUX_LIB_DIRS)
    return _real([d for d in dirs if os.path.isdir(d)] + tz_roots()), _real(list(LINUX_LIB_FILES) + device_files())


def exec_files(exe: str) -> list[str]:
    """The interpreter and the program loader it names: the only files the Linux layer lets the process run."""
    out = [os.path.realpath(exe)]
    try:
        with open(exe, "rb") as f:
            loader = elf_interpreter(f.read(65_536))
    except OSError:
        loader = None
    if loader:
        out.append(os.path.realpath(loader))
    return _real(out)


# ------------------------------------------------------------------------------------------------ entry points

# The child's command line: `python -I -S -B -X utf8 -c BOOT <package folder> <args JSON>`. The package is loaded
# from its own folder (never by listing the folder above it, which the OS layer does not open).
CHILD_FLAGS = ("-I", "-S", "-B", "-X", "utf8")
_BOOT_PKG = ("import sys, os, importlib.util as u; d = sys.argv[1]; "
             "s = u.spec_from_file_location('pstviewer', os.path.join(d, '__init__.py'), "
             "submodule_search_locations=[d]); m = u.module_from_spec(s); sys.modules['pstviewer'] = m; "
             "s.loader.exec_module(m); ")
RUN_BOOT = _BOOT_PKG + "from pstviewer.sandboxrun import main; main()"
LAUNCH_BOOT = _BOOT_PKG + "from pstviewer.sandboxos import launch; launch()"


def expected() -> str:
    """The OS layer this platform tries ("none" where there is none)."""
    if sys.platform == "darwin":
        return LAYER_MACOS if macos_available() else LAYER_NONE
    if sys.platform.startswith("linux"):
        return "linux-seccomp+landlock"
    return LAYER_NONE


def apply(work: str, read_roots: list[str], read_files: list[str],
          exec_files: list[str] = ()) -> tuple[str, list[str]]:
    """Apply the Linux layer to the calling process (the launcher). Returns (layer name, notes): the name is "none"
    when nothing could be applied. Never raises for a refusal: the runner records the layer and decides (strict
    mode refuses to run without a file layer). On macOS the parent applies the layer (macos_command)."""
    if not sys.platform.startswith("linux"):
        return LAYER_NONE, ["this platform's OS layer is not applied in the child"]
    try:
        return _apply_linux(work, read_roots, read_files, list(exec_files))
    except (OSError, ValueError, AttributeError) as exc:
        return LAYER_NONE, [f"OS layer not applied ({type(exc).__name__}: {str(exc)[:160]})"]


def launch() -> None:
    """The launcher (Linux): apply the OS layer to this process, then exec the interpreter on the runner. The exec
    replaces this process image, so the ctypes used here is gone before the code's Python starts; the layer, the
    status pipe (an inherited descriptor) and stdin (the job) carry over. The layer applied is handed on in the
    runner's arguments; the runner reports it before the code starts."""
    pkg_dir, args = sys.argv[1], json.loads(sys.argv[2])
    exe = interpreter()
    if sys.platform.startswith("linux") and args.get("os_layer") != "off":
        dirs, files = linux_roots(pkg_dir)
        layer, notes = apply(str(args["work"]), dirs, files, exec_files(exe))
        args["layer"], args["notes"] = layer, notes[:5]
    try:
        os.execv(exe, [exe, *CHILD_FLAGS, "-c", RUN_BOOT, pkg_dir, json.dumps(args)])
    except OSError as exc:
        msg = {"launch_failed": f"{type(exc).__name__}: {exc.strerror or exc}"[:200], "layer": args.get("layer")}
        try:
            os.write(int(args["status_fd"]), ("\n" + json.dumps(msg) + "\n").encode("ascii", "replace"))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        os._exit(4)
