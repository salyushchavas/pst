"""Settings, read from environment variables (all optional)."""

from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path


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


GB = 1024 ** 3
MB = 1024 ** 2

# Where uploaded files and extracted data live while someone is viewing them.
# This folder is emptied every time the server starts: nothing survives a restart.
WORK_DIR = Path(os.environ.get("PSTV_WORK_DIR") or Path(tempfile.gettempdir()) / "pst-viewer-work").resolve()

HOST = os.environ.get("PSTV_HOST", "127.0.0.1")
PORT = _int("PSTV_PORT", 8080)

# Automatic deletion.
IDLE_MINUTES = _int("PSTV_IDLE_MINUTES", 30)      # deleted this long after the browser tab is closed
MAX_HOURS = _int("PSTV_MAX_HOURS", 12)            # hard limit, even if the tab stays open

# Size and capacity.
MAX_FILE_GB = _float("PSTV_MAX_FILE_GB", 0)       # 0 = no fixed limit, only free disk space
DISK_RESERVE_GB = _float("PSTV_DISK_RESERVE_GB", 2)
SPACE_FACTOR = _float("PSTV_SPACE_FACTOR", 2.2)   # file + extracted attachments, text and index
MAX_PARALLEL_JOBS = max(1, _int("PSTV_MAX_PARALLEL_JOBS", 2))
MAX_SESSIONS_PER_BROWSER = _int("PSTV_MAX_SESSIONS_PER_BROWSER", 5)
CHUNK_MB = _int("PSTV_CHUNK_MB", 16)              # upload piece size used by the browser
MAX_PATCH_MB = 512                                # largest single upload piece the server accepts

# Memory limit for the file-reading process, in GB (Linux only; 0 = none).
WORKER_MEMORY_GB = _float("PSTV_WORKER_MEMORY_GB", 6)

# Optional shared access code (for example, an office-wide code). Empty = open to anyone
# who can reach the server, so protect it with your network or a reverse proxy.
ACCESS_CODE = os.environ.get("PSTV_ACCESS_CODE", "")

# Set to 1 when the portal is served over HTTPS, so cookies are marked Secure.
SECURE_COOKIES = os.environ.get("PSTV_SECURE_COOKIES", "0") == "1"

# Per-process secret used to sign the access cookie. A restart invalidates it,
# which is fine because a restart also deletes all files.
SERVER_SECRET = secrets.token_bytes(32)

STATIC_DIR = Path(__file__).parent / "static"

# How the program runs. Set by the launcher (python -m pstviewer [--server]).
#   "local":  on one person's computer. Files are opened where they are (no upload, no copy).
#   "server": shared office server. People upload files through the browser.
MODE = "local"
# True only in local mode while listening on this computer alone (127.0.0.1): enables
# "Open a file from this computer", which reads the original file in place.
LOCAL_FILES = False
# Optional folder on the server where IT can place very large files, so nobody has to upload them.
# Files there are opened in place and never changed or deleted. Visible to everyone with access.
IMPORT_DIR = Path(os.environ["PSTV_IMPORT_DIR"]).resolve() if os.environ.get("PSTV_IMPORT_DIR") else None
# Folder with the desktop versions offered on the page ("Use it on your own computer").
# Filled by packaging/build_app.py; any .zip/.exe/.dmg/.msi/.tar.gz placed here is offered.
DOWNLOADS_DIR = Path(os.environ.get("PSTV_DOWNLOADS_DIR") or Path(__file__).resolve().parent.parent / "dist" / "downloads")
# Local mode: stop the program this many minutes after the last browser tab was closed (0 = never).
EXIT_WHEN_IDLE_MINUTES = _int("PSTV_EXIT_WHEN_IDLE_MINUTES", 10)


def max_file_bytes() -> int:
    return int(MAX_FILE_GB * GB) if MAX_FILE_GB > 0 else 0
