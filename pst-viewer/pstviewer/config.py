"""Settings, read from environment variables (all optional). README.md lists them all."""

from __future__ import annotations

import ipaddress
import os
import secrets
import socket
import threading
from pathlib import Path

from .workfolder import platform_cache_dir


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _list(name: str, default: str = "") -> list[str]:
    raw = os.environ.get(name)
    raw = default if raw is None else raw
    return [x.strip() for x in raw.replace(";", ",").split(",") if x.strip()]


GB = 1024 ** 3
MB = 1024 ** 2

# Where files are kept while someone is viewing them. The viewer makes its own "pst-viewer-work" folder inside
# this one and never touches anything else in it. Default: this user's cache folder.
WORK_DIR = Path(os.environ.get("PSTV_WORK_DIR") or platform_cache_dir()).expanduser().resolve()

HOST = os.environ.get("PSTV_HOST", "")
PORT = _int("PSTV_PORT", 8080)

# Automatic deletion.
IDLE_MINUTES = _int("PSTV_IDLE_MINUTES", 30)      # deleted this long after the browser tab is closed
MAX_HOURS = _int("PSTV_MAX_HOURS", 12)            # hard limit, even if the tab stays open
UPLOAD_STALL_MINUTES = _int("PSTV_UPLOAD_STALL_MINUTES", 30)  # unfinished upload with no new data: deleted

# Size and capacity.
MAX_FILE_GB = _float("PSTV_MAX_FILE_GB", 0)       # 0 = no fixed limit, only free disk space
DISK_RESERVE_GB = _float("PSTV_DISK_RESERVE_GB", 2)
SPACE_FACTOR = _float("PSTV_SPACE_FACTOR", 2.2)   # file + extracted attachments, text and index
MAX_PARALLEL_JOBS = max(1, _int("PSTV_MAX_PARALLEL_JOBS", 2))
MAX_SESSIONS_PER_BROWSER = _int("PSTV_MAX_SESSIONS_PER_BROWSER", 5)
MAX_UPLOADS_PER_IP = _int("PSTV_MAX_UPLOADS_PER_IP", 10)  # unfinished uploads from one network address
UPLOAD_PROBES_PER_IP = _int("PSTV_UPLOAD_PROBES_PER_IP", 20)  # uploads refused for space or cancelled at once, per 15 min
CHUNK_MB = _int("PSTV_CHUNK_MB", 16)              # upload piece size used by the browser
MAX_PATCH_MB = 512                                # largest single upload piece the server accepts
MAX_JSON_BYTES = 64 * 1024                        # largest request body other than an upload piece

# Limits for the file-reading process.
WORKER_MEMORY_GB = _float("PSTV_WORKER_MEMORY_GB", 6)       # memory, in GB (Linux only; 0 = none)
READ_MINUTES_MIN = _int("PSTV_READ_MINUTES_MIN", 60)        # time allowed to read a file: at least this...
READ_MINUTES_PER_GB = _float("PSTV_READ_MINUTES_PER_GB", 10)  # ...or this per GB of file, whichever is more
STALL_MINUTES = _int("PSTV_STALL_MINUTES", 10)              # stopped if no progress for this long (0 = never)

# Optional shared access code (for example, an office-wide code). Empty = open to anyone
# who can reach the server, so protect it with your network or a reverse proxy.
ACCESS_CODE = os.environ.get("PSTV_ACCESS_CODE", "")
ACCESS_HOURS = _int("PSTV_ACCESS_HOURS", MAX_HOURS)         # how long an entered code stays valid in a browser
ACCESS_TRIES_PER_IP = _int("PSTV_ACCESS_TRIES_PER_IP", 20)  # wrong codes allowed per address per 15 minutes
ACCESS_TRIES_TOTAL = _int("PSTV_ACCESS_TRIES_TOTAL", 200)   # wrong codes allowed from everyone per 15 minutes
ACCESS_WINDOW_SECONDS = 15 * 60

# Force Secure cookies even when the request does not look like HTTPS. Normally not needed: cookies are
# marked Secure automatically for HTTPS requests, including X-Forwarded-Proto: https from a trusted proxy.
SECURE_COOKIES = os.environ.get("PSTV_SECURE_COOKIES", "0") == "1"

# Reverse proxy. X-Forwarded-For/-Proto (or CLIENT_IP_HEADER) are read only when PROXY is on, and only
# from these addresses (IPs or ranges like 10.0.0.0/8; "*" = any, only if nothing else can reach the port).
PROXY = os.environ.get("PSTV_PROXY", "0") == "1"
PROXY_IPS = _list("PSTV_PROXY_IPS", "127.0.0.1,::1")
CLIENT_IP_HEADER = os.environ.get("PSTV_CLIENT_IP_HEADER", "").strip().lower()  # e.g. x-real-ip

# Host names the server answers to (server mode), on top of the defaults (see allowed_hosts()).
EXTRA_ALLOWED_HOSTS = _list("PSTV_ALLOWED_HOSTS", "")

# Railway (https://railway.com) sets these. Its edge proxy is the only way in, it overwrites X-Real-IP with
# the real client address, and its proxy addresses are not published.
ON_RAILWAY = bool(os.environ.get("RAILWAY_ENVIRONMENT_ID") or os.environ.get("RAILWAY_SERVICE_ID")
                  or os.environ.get("RAILWAY_PROJECT_ID"))
RAILWAY_PUBLIC_DOMAIN = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip().lower()

LOG_FILE = os.environ.get("PSTV_LOG_FILE", "")

# Per-process secrets. A restart makes every cookie invalid, which is fine because a restart also deletes all files.
SERVER_SECRET = secrets.token_bytes(32)
LAUNCH_KEY = secrets.token_urlsafe(32)      # desktop app: signs one-time start links (kept in a private file)
INSTANCE_ID = secrets.token_hex(8)          # public: tells a second launch which program answers on a port

STATIC_DIR = Path(__file__).parent / "static"

# How the program runs. Set by the launcher (python -m pstviewer [--server]).
#   "local":  on one person's computer. Files are opened where they are (no upload, no copy).
#   "server": shared office server. People upload files through the browser.
MODE = "local"
# True only in local mode while listening on this computer alone (127.0.0.1): enables
# "Open a file from this computer", which reads the original file in place.
LOCAL_FILES = False
BIND_HOST = "127.0.0.1"
ALLOWED_HOSTS: frozenset[str] = frozenset()
# Optional folder on the server where IT can place very large files, so nobody has to upload them.
# Files there are opened in place and never changed or deleted. Visible to everyone with access.
IMPORT_DIR = Path(os.environ["PSTV_IMPORT_DIR"]).resolve() if os.environ.get("PSTV_IMPORT_DIR") else None
# Folder with the desktop versions offered on the page ("Use it on your own computer").
# Filled by packaging/build_bundles.py; any .zip/.exe/.dmg/.msi/.tar.gz placed here is offered.
DOWNLOADS_DIR = Path(os.environ.get("PSTV_DOWNLOADS_DIR") or Path(__file__).resolve().parent.parent / "dist" / "downloads")
# Local mode: stop the program this many minutes after the last browser tab was closed (0 = never).
EXIT_WHEN_IDLE_MINUTES = _int("PSTV_EXIT_WHEN_IDLE_MINUTES", 10)

LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def max_file_bytes() -> int:
    return int(MAX_FILE_GB * GB) if MAX_FILE_GB > 0 else 0


def job_seconds(size: int) -> int:
    """Time allowed for one read or download job on a file of this size."""
    return int(max(READ_MINUTES_MIN, READ_MINUTES_PER_GB * size / GB) * 60)


def _machine_names() -> set[str]:
    names: set[str] = set()
    try:
        hn = socket.gethostname().strip().lower().rstrip(".")
    except OSError:
        hn = ""
    if hn:
        short = hn.split(".")[0]
        names |= {hn, short, short + ".local"}
    # getfqdn can wait on DNS: give it two seconds at most.
    box: list[str] = []
    t = threading.Thread(target=lambda: box.append(socket.getfqdn()), daemon=True)
    t.start()
    t.join(2)
    fq = box[0].strip().lower().rstrip(".") if box and box[0] else ""
    if fq and not fq.endswith(".arpa"):
        names.add(fq)
    return names


def compute_allowed_hosts() -> frozenset[str]:
    """Host names this copy answers to. Any other Host header is refused, which blocks DNS rebinding
    (a web page that points its own domain name at this server).

    Local mode on this computer only: localhost, 127.0.0.1 and ::1.
    Otherwise: those, the listening address, this computer's own names, any address typed as digits
    (an IP address cannot be used for DNS rebinding), Railway's public domain when running there, and
    everything in PSTV_ALLOWED_HOSTS ("*" turns the check off, "*.example.com" allows subdomains)."""
    if MODE == "local" and LOCAL_FILES:
        return LOOPBACK_NAMES
    names = set(LOOPBACK_NAMES)
    if BIND_HOST and BIND_HOST not in ("0.0.0.0", "::"):
        names.add(BIND_HOST.lower().strip("[]"))
    names |= _machine_names()
    if ON_RAILWAY:
        if RAILWAY_PUBLIC_DOMAIN:
            names.add(RAILWAY_PUBLIC_DOMAIN)
        names.add("healthcheck.railway.app")   # Railway's deploy health check uses this Host
    names |= {h.lower().rstrip(".") for h in EXTRA_ALLOWED_HOSTS}
    return frozenset(names)


def ip_networks(values: list[str]) -> list:
    out = []
    for v in values:
        try:
            out.append(ipaddress.ip_network(v, strict=False))
        except ValueError:
            continue
    return out
