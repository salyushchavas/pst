"""The folder where temporary files live while a file is open, and how running copies share it safely.

    <PSTV_WORK_DIR, or this user's cache folder>/
        pst-viewer-work/            made by the viewer and marked as its own; nothing outside it is ever deleted
            .pst-viewer-work        the marker
            drain                   optional flag set by IT: stop taking new files (see README)
            run-<random>/           one per running copy, locked by that copy while it runs
                .pst-viewer-run     the marker
                lock                held with an operating-system file lock while the copy runs
                info.json           port and start key, so a second launch can open the running copy
                <session id>/       one per open file

A copy deletes only run folders whose lock is free (their program has stopped) and that carry the marker,
so two copies can run side by side without deleting each other's files.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import sys
import time
from pathlib import Path

APP_FOLDER = "pst-viewer-work"
MARKER = ".pst-viewer-work"
RUN_PREFIX = "run-"
RUN_MARKER = ".pst-viewer-run"
TICKET_SECONDS = 600


class WorkFolderError(Exception):
    """A problem with the work folder that the person starting the viewer has to fix."""


# ---------------------------------------------------------------------- checks
def _check_private(path: Path, what: str) -> None:
    """The folder must belong to this user and must not be writable by other users (POSIX only;
    on Windows the per-user folders are protected by their access lists)."""
    if os.name != "posix":
        return
    st = path.stat()
    if st.st_uid != os.geteuid():
        raise WorkFolderError(
            f"The {what} {path} belongs to another user account, so the viewer will not use it.\n"
            "Set PSTV_WORK_DIR to a folder that belongs to the account running the viewer.")
    if st.st_mode & 0o022:
        raise WorkFolderError(
            f"Other users can change files in the {what} {path} (it is group- or world-writable).\n"
            f"Make it private (chmod 700 \"{path}\") or set PSTV_WORK_DIR to a private folder.")


def ensure_app_dir(base: Path) -> Path:
    """Check the configured folder and return the viewer's own subfolder inside it, creating it if needed."""
    base = Path(base)
    try:
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise WorkFolderError(
            f"The viewer cannot create its work folder {base} ({exc.strerror or exc}).\n"
            "Set PSTV_WORK_DIR to a folder this account can write to.") from exc
    if not base.is_dir():
        raise WorkFolderError(f"The work folder {base} is not a folder. Set PSTV_WORK_DIR to a folder.")
    _check_private(base, "work folder")

    app = base / APP_FOLDER
    if app.is_symlink():
        raise WorkFolderError(f"{app} is a link, not a folder. Remove it or set PSTV_WORK_DIR to another folder.")
    if not app.exists():
        try:
            app.mkdir(mode=0o700)
        except OSError as exc:
            raise WorkFolderError(
                f"The viewer cannot write to its work folder {base} ({exc.strerror or exc}).\n"
                "Give this account write access, or set PSTV_WORK_DIR to a folder it can write to. "
                "(On Railway this is handled by the image; see README.)") from exc
        (app / MARKER).write_text("Temporary files of PST Viewer. Safe to delete while the viewer is not running.\n")
        return app
    if not app.is_dir():
        raise WorkFolderError(f"{app} is a file, not a folder. Move it away or set PSTV_WORK_DIR to another folder.")
    _check_private(app, "folder")
    if not (app / MARKER).is_file():
        if any(app.iterdir()):
            raise WorkFolderError(
                f"The folder {app} already exists and holds files the viewer did not make. Nothing was deleted.\n"
                "Move those files away, or set PSTV_WORK_DIR to another folder.")
        (app / MARKER).write_text("Temporary files of PST Viewer. Safe to delete while the viewer is not running.\n")
    if os.name == "posix":
        os.chmod(app, 0o700)
    return app


# ---------------------------------------------------------------------- file locks
def _lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _is_run_dir(p: Path) -> bool:
    return (p.name.startswith(RUN_PREFIX) and p.is_dir() and not p.is_symlink()
            and (p / RUN_MARKER).is_file())


def _held(run_dir: Path) -> bool:
    """True if the copy that owns this run folder is still running (its lock is taken)."""
    try:
        fd = os.open(run_dir / "lock", os.O_RDWR)
    except FileNotFoundError:
        return False
    except OSError:
        return True   # cannot tell: leave it alone
    try:
        if _lock(fd):
            _unlock(fd)
            return False
        return True
    finally:
        os.close(fd)


def rmtree(path: Path) -> None:
    """Delete a folder, retrying briefly for files that Windows still has open."""
    for attempt in range(5):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.2 * (attempt + 1))


def clean_stale(app: Path) -> int:
    """Delete the run folders of copies that are no longer running. Returns how many were deleted."""
    if not (app / MARKER).is_file():
        return 0
    n = 0
    for child in list(app.iterdir()):
        if _is_run_dir(child) and not _held(child):
            rmtree(child)
            n += 1
    return n


def live_runs(app: Path) -> list[dict]:
    """The info files of copies that are running now, newest first."""
    out = []
    if not (app / MARKER).is_file():
        return out
    for child in app.iterdir():
        if _is_run_dir(child) and _held(child):
            try:
                info = json.loads((child / "info.json").read_text())
                info["_mtime"] = (child / "info.json").stat().st_mtime
                out.append(info)
            except (OSError, ValueError):
                continue
    return sorted(out, key=lambda i: i["_mtime"], reverse=True)


class Run:
    """This copy's own locked folder."""

    def __init__(self, app: Path):
        self.app = app
        self.path = app / f"{RUN_PREFIX}{secrets.token_hex(8)}"
        self.path.mkdir(mode=0o700)
        (self.path / RUN_MARKER).write_text("")
        self._fd: int | None = os.open(self.path / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        os.write(self._fd, b"\0")
        if not _lock(self._fd):
            os.close(self._fd)
            self._fd = None
            raise WorkFolderError(f"Could not lock {self.path}.")
        self.closed = False

    def write_info(self, data: dict) -> None:
        tmp = self.path / "info.json.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.path / "info.json")

    def close(self, delete: bool = True) -> None:
        """Release the lock and delete everything in the run folder. Safe to call more than once."""
        if self.closed:
            return
        self.closed = True
        if self._fd is not None:
            _unlock(self._fd)
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        if delete and (self.path / RUN_MARKER).is_file():
            rmtree(self.path)


def start_run(app: Path) -> Run:
    clean_stale(app)
    return Run(app)


def drain_flag(app: Path | None) -> Path | None:
    return app / "drain" if app is not None else None


# ---------------------------------------------------------------------- start links for the desktop app
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def make_ticket(key: str, now: float | None = None) -> str:
    """A one-time, short-lived value for /start?t=... Anyone who can read the run folder's info file
    (only this user account) can make one."""
    nonce = _b64(secrets.token_bytes(12))
    ts = str(int(now if now is not None else time.time()))
    mac = hmac.new(key.encode(), f"start|{nonce}|{ts}".encode(), hashlib.sha256).digest()
    return f"{nonce}.{ts}.{_b64(mac)}"


def check_ticket(key: str, ticket: str, now: float | None = None) -> str | None:
    """Return the ticket's nonce if it is genuine and fresh, else None (one-time use is checked by the caller)."""
    try:
        nonce, ts, mac = ticket.split(".")
        issued = int(ts)
    except (ValueError, AttributeError):
        return None
    want = _b64(hmac.new(key.encode(), f"start|{nonce}|{ts}".encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(want, mac):
        return None
    age = (now if now is not None else time.time()) - issued
    if age < -60 or age > TICKET_SECONDS:
        return None
    return nonce


def platform_cache_dir() -> Path:
    """This user's own cache folder: %LOCALAPPDATA% on Windows, ~/Library/Caches on Mac, $XDG_CACHE_HOME or
    ~/.cache on Linux."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return Path(base) if base else Path.home() / "AppData" / "Local"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches"
    xdg = os.environ.get("XDG_CACHE_HOME")
    return Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".cache"
