"""Settings, read from environment variables (all optional). README.md lists them all."""

from __future__ import annotations

import ipaddress
import logging
import os
import secrets
import socket
import threading
import urllib.parse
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


def _bounded(value, low, high):
    return max(low, min(high, value))


GB = 1024 ** 3
MB = 1024 ** 2

# Where files are kept while someone is viewing them. The viewer makes its own "pst-viewer-work" folder inside
# this one and never touches anything else in it. Default: this user's cache folder.
WORK_DIR = Path(os.environ.get("PSTV_WORK_DIR") or platform_cache_dir()).expanduser().resolve()

HOST = os.environ.get("PSTV_HOST", "")
PORT = _int("PSTV_PORT", 8080)

# Automatic deletion.
IDLE_MINUTES = _int("PSTV_IDLE_MINUTES", 30)      # deleted this long after the browser tab is closed
MAX_HOURS = _int("PSTV_MAX_HOURS", 12)            # hard limit, even if the tab stays open (0 = none: the desktop app,
                                                  # unless PSTV_MAX_HOURS says otherwise)
SILENT_HOURS = _int("PSTV_SILENT_HOURS", 24)      # desktop app: a page that is open but asleep keeps its file this long
UPLOAD_STALL_MINUTES = _int("PSTV_UPLOAD_STALL_MINUTES", 30)  # unfinished upload with no new data: deleted

# Size and capacity.
MAX_FILE_GB = _float("PSTV_MAX_FILE_GB", 0)       # 0 = no fixed limit, only free disk space
DISK_RESERVE_GB = _float("PSTV_DISK_RESERVE_GB", 2)
SPACE_FACTOR = _float("PSTV_SPACE_FACTOR", 2.2)   # file + extracted attachments, text and index
# A file opened where it lies: only what is read from it takes space. Measured on two real mailboxes: 0.36 and 0.52 of the file.
# A cached mailbox of Outlook 2013 and later (.ost) is stored packed, so what is read from it can be larger than the file.
SPACE_FACTOR_IN_PLACE = SPACE_FACTOR - 1 if os.environ.get("PSTV_SPACE_FACTOR") else 0.7
SPACE_FACTOR_PACKED = max(1.2, SPACE_FACTOR_IN_PLACE)
MAX_PARALLEL_JOBS = max(1, _int("PSTV_MAX_PARALLEL_JOBS", 2))
MAX_SESSIONS_PER_BROWSER = _int("PSTV_MAX_SESSIONS_PER_BROWSER", 5)
MAX_UPLOADS_PER_IP = _int("PSTV_MAX_UPLOADS_PER_IP", 10)  # unfinished uploads from one network address
UPLOAD_PROBES_PER_IP = _int("PSTV_UPLOAD_PROBES_PER_IP", 20)  # uploads refused for space or cancelled at once, per 15 min
# Uploads that are read while they come in (readalong.py), at the same time; 0: a file is read once it is all there. Not on Windows, where a
# file written out of order is filled with zeros first.
READ_ALONG = 0 if os.name == "nt" else max(0, _int("PSTV_READ_ALONG", 2))
CHUNK_MB = _int("PSTV_CHUNK_MB", 16)              # upload piece size used by the browser
MAX_PATCH_MB = 512                                # largest single upload piece the server accepts
MAX_JSON_BYTES = 64 * 1024                        # largest request body other than an upload piece

# Limits for the file-reading process.
WORKER_MEMORY_GB = _float("PSTV_WORKER_MEMORY_GB", 6)       # memory, in GB (Linux only; 0 = none)
READ_MINUTES_MIN = _int("PSTV_READ_MINUTES_MIN", 60)        # time allowed to read a file: at least this...
READ_MINUTES_PER_GB = _float("PSTV_READ_MINUTES_PER_GB", 10)  # ...or this per GB of file, whichever is more
STALL_MINUTES = _int("PSTV_STALL_MINUTES", 10)              # stopped if no progress for this long (0 = never)

# The Python sandbox (sandbox.py) for code the AI writes. Strict: refuse to run code unless an OS-level sandbox
# that isolates files (macOS Seatbelt, or Linux Landlock with seccomp; seccomp alone is not enough) is in force as
# well as the in-process checks. Not set: strict on the website, where a person's mailbox lies beside everybody else's, and
# not on a person's own computer. PSTV_SANDBOX_STRICT=0 turns it off on the website too (IT's own decision).
SANDBOX_STRICT = {"1": True, "true": True, "yes": True, "on": True, "0": False, "false": False, "no": False, "off": False}.get(
    os.environ.get("PSTV_SANDBOX_STRICT", "").strip().lower())

# Optional shared access code (for example, an office-wide code). Empty = open to anyone
# who can reach the server, so protect it with your network or a reverse proxy.
ACCESS_CODE = os.environ.get("PSTV_ACCESS_CODE", "")
ACCESS_HOURS = _int("PSTV_ACCESS_HOURS", MAX_HOURS or 12)         # how long an entered code stays valid in a browser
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


def sandbox_strict() -> bool:
    return MODE == "server" if SANDBOX_STRICT is None else SANDBOX_STRICT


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

# Ask the mailbox (questions answered by an outside AI service). Off unless GROQ_API_KEY is set.
# The key is read once, here, and removed from the environment, so no child process (file reading, downloads,
# attachment text) ever inherits it. Only the ask child receives it, as an argument (llm.provider_settings).
# There is exactly one key: a second key in the environment is ignored.
_GROQ_KEY: str = os.environ.pop("GROQ_API_KEY", "").strip()
AI_PROVIDER = os.environ.get("PSTV_AI_PROVIDER", "groq").strip().lower() or "groq"   # only "groq" in v1
GROQ_MODEL = os.environ.get("PSTV_GROQ_MODEL", "").strip() or "openai/gpt-oss-120b"
GROQ_BASE_URL = (os.environ.get("PSTV_GROQ_BASE_URL", "").strip() or "https://api.groq.com/openai/v1").rstrip("/")
# Tests only: also accept http:// to this computer, for a local fake of the AI service.
_ALLOW_LOOPBACK_HTTP = False

# Groq free-tier limits. Daily limits refill continuously over a rolling 24 hours (there is no daily reset).
# Used until Groq states its own limits in an answer (ratelimit.Limiter): a paid plan needs none of these. Set by
# the site's owner, each is a cap: the lower of it and Groq's is used. GROQ_LIMITS_SET names the ones set.
def _positive_set(name: str) -> bool:
    """The env var holds a whole number of at least 1 (anything else is ignored, so it is not a cap)."""
    raw = os.environ.get(name, "").strip()
    try:
        ok = int(raw) >= 1
    except ValueError:
        ok = False
    if raw and not ok:
        logging.getLogger("pstviewer.ask").warning("%s is not a whole number of at least 1; it is ignored", name)
    return ok


GROQ_LIMITS_SET = frozenset(name for env, name in (("PSTV_GROQ_TOKENS_PER_MINUTE", "tpm"),
                                                   ("PSTV_GROQ_REQUESTS_PER_DAY", "rpd"),
                                                   ("PSTV_GROQ_TOKENS_PER_DAY", "tpd"))
                            if _positive_set(env))
# An unreadable value (not a whole number of at least 1) is really ignored: the default applies, as logged.
GROQ_TOKENS_PER_MINUTE = max(1000, _int("PSTV_GROQ_TOKENS_PER_MINUTE", 8000) if "tpm" in GROQ_LIMITS_SET else 8000)
GROQ_REQUESTS_PER_DAY = max(2, _int("PSTV_GROQ_REQUESTS_PER_DAY", 1000) if "rpd" in GROQ_LIMITS_SET else 1000)
GROQ_TOKENS_PER_DAY = max(GROQ_TOKENS_PER_MINUTE,
                          _int("PSTV_GROQ_TOKENS_PER_DAY", 200_000) if "tpd" in GROQ_LIMITS_SET else 200_000)
AI_MAX_REQUEST_TOKENS = _bounded(_int("PSTV_AI_MAX_REQUEST_TOKENS", 6500), 1000, GROQ_TOKENS_PER_MINUTE)
AI_MAX_OUTPUT_TOKENS = _bounded(_int("PSTV_AI_MAX_OUTPUT_TOKENS", 2500), 256, AI_MAX_REQUEST_TOKENS - 500)
AI_TIMEOUT_SECONDS = _bounded(_float("PSTV_AI_TIMEOUT_SECONDS", 60), 5.0, 600.0)

# Optional code that unlocks Ask alone (PSTV_ACCESS_CODE still gates the whole site). Recommended on public
# sites: the free allowance is shared by everyone who uses the server.
ASK_CODE = os.environ.get("PSTV_ASK_CODE", "")
# What this office means by its own words (who a client is, whose a personal address is), in plain sentences written by
# the site's owner. Given to the AI with every question; the program itself knows no business.
ASK_TERMS = " ".join(os.environ.get("PSTV_ASK_TERMS", "").replace("<<<", "").replace(">>>", "").split())[:1500]
# How hard the AI thinks at each step of a question (low, medium or high) on a paid plan. low was right far less often
# with a search like this one (9.5% against 23.7% at medium for this model, arxiv.org/abs/2508.06600).
ASK_EFFORT = os.environ.get("PSTV_ASK_EFFORT", "medium").strip().lower()
if ASK_EFFORT not in ("low", "medium", "high"):
    ASK_EFFORT = "medium"
# Each step of a question sent as the conversation the model was trained on (its own call and reasoning, then the
# result), on a paid plan. 0: the steps as one text, its reasoning thrown away at every step (as before).
ASK_TURNS = _int("PSTV_ASK_TURNS", 1) != 0
# a search also shows the emails that say the matter in other words, or name it by a number or a family name (askagent.Mailbox._other_words)
ASK_OTHER_WORDS = _int("PSTV_ASK_OTHER_WORDS", 1) != 0
# an answer that needs every one of something (a list, a count, a total) and rests on searches alone: every email is read for it first. Off: it took
# questions about one person for such ones and cost five times as much, and no gain was ever measured (28 December 2026)
ASK_EVERY_ONE = _int("PSTV_ASK_EVERY_ONE", 0) != 0
# before an answer stands, the emails that name whom or what the question names are opened, so many at most (askagent._of_the_named); 0: none
ASK_NAMED = _int("PSTV_ASK_NAMED", 20)
# ... and already before the AI's first step, where the question names somebody or something
ASK_NAMED_FIRST = _int("PSTV_ASK_NAMED_FIRST", 1) != 0
# before an answer stands, one small request asks what in the opened emails makes a statement of it wrong (askagent._second_look); 0: not asked
ASK_SECOND_LOOK = _int("PSTV_ASK_SECOND_LOOK", 1) != 0
# a list from a mailbox small enough to be read whole is read for on several paths by so many readers at once, while the AI writes its first answer
# (asklist.py). 0: the AI's own answer alone
ASK_READ_AGAIN = max(0, min(20, _int("PSTV_ASK_READ_AGAIN", 10)))
# emails a search showed and nobody opened that are opened before a list or a changed answer stands (0: none)
ASK_REST = _int("PSTV_ASK_REST", 16)
# a downloaded file holds the data and nothing else: no question on top, no notes, no list of sources (owner, 2026-12-29); 0: as the chat shows the answer
FILES_DATA_ONLY = _int("PSTV_FILES_DATA_ONLY", 1) != 0
# a mailbox whose every email fits in so many tokens is put before the AI whole at its first lookup, instead of the hits of a search (0: never)
ASK_WHOLE = _int("PSTV_ASK_WHOLE", 30_000)
# a value that the emails read give to another person, matter or time than the answer does: sent back once, then said under the answer
ASK_RECORDS = _int("PSTV_ASK_RECORDS", 1) != 0
# under an answer that needs every one of something and rests on searches: that it does (one small request finds out whether it does)
ASK_SAY_SEARCHED = _int("PSTV_ASK_SAY_SEARCHED", 1) != 0
# When the AI cannot tell what list the user wants, it asks in the chat before the mailbox is read for it (askbrief).
# 0: it never asks, and reads what it takes to be meant.
ASK_CONFIRM = os.environ.get("PSTV_ASK_CONFIRM", "1").strip() not in ("0", "false", "no")

# How much one question reads, and how it is cut into AI requests (estimated tokens).
ASK_MAX_UNITS = _bounded(_int("PSTV_ASK_MAX_UNITS", 400), 1, 2000)            # safety cap, conversations per question
ASK_WAVE = _bounded(_int("PSTV_ASK_WAVE", 30), 5, 200)                         # conversations prepared at a time
ASK_PERSON_MAX_UNITS = _bounded(_int("PSTV_ASK_PERSON_MAX_UNITS", 40), 1, 2000)
ASK_UNITS_PER_CALL = _bounded(_int("PSTV_ASK_UNITS_PER_CALL", 3), 1, 5)
ASK_DATA_TOKENS = _bounded(_int("PSTV_ASK_DATA_TOKENS", 2600), 300, AI_MAX_REQUEST_TOKENS)
ASK_UNIT_TOKENS = _bounded(_int("PSTV_ASK_UNIT_TOKENS", 1300), 200, ASK_DATA_TOKENS)
ASK_RESUME_TOKENS = _bounded(_int("PSTV_ASK_RESUME_TOKENS", 700), 100, ASK_UNIT_TOKENS)
# Which batch sizes the site's owner set: on a paid plan the others grow (askjob.PAID_BATCH), these stay as set.
ASK_BATCH_SET = frozenset(name for env, name in (("PSTV_ASK_UNITS_PER_CALL", "units_per_call"),
                                                 ("PSTV_ASK_DATA_TOKENS", "data_tokens"),
                                                 ("PSTV_AI_MAX_REQUEST_TOKENS", "max_request_tokens"),
                                                 ("PSTV_AI_MAX_OUTPUT_TOKENS", "max_output_tokens"))
                          if _positive_set(env))

# Queue and fairness. Up to AI_CHILDREN questions are answered at once on the whole server (each in its own child
# process, one at a time per browser); they share the key's per-minute and daily limits through the ledger, where
# each request waits its turn. On the free plan the per-minute tokens set the pace however many run, so
# AI_CHILDREN_FREE of them (one unless set): the others wait in the queue and each is answered as soon as it can be.
AI_CHILDREN = _bounded(_int("PSTV_AI_CHILDREN", 3), 1, 8)
AI_CHILDREN_FREE = _bounded(_int("PSTV_AI_CHILDREN_FREE", 1), 1, 8)
ASK_MAX_ASKS_PER_SESSION = _bounded(_int("PSTV_ASK_MAX_ASKS_PER_SESSION", 100), 1, 200)
# Groq's list price of the default model (openai/gpt-oss-120b), dollars per million tokens (console.groq.com model
# page, read 2026-12-21): Ask's estimate of what a step costs before it starts. Cached input is a prompt prefix
# Groq already holds (it caches exact prefixes automatically, not guaranteed): estimates never count on it.
# Change these if Groq changes its price or another model is used.
AI_PRICE_INPUT = _float("PSTV_AI_PRICE_INPUT", 0.33)
AI_PRICE_CACHED = _float("PSTV_AI_PRICE_CACHED", 0.17)
AI_PRICE_OUTPUT = _float("PSTV_AI_PRICE_OUTPUT", 0.71)


def ai_cost(input_tokens: float, output_tokens: float, cached_tokens: float = 0) -> float:
    """Dollars for this many tokens at the prices above: cached_tokens is the part of input_tokens Groq served from
    its prompt cache (billed at AI_PRICE_CACHED)."""
    cached = max(0.0, min(float(cached_tokens or 0), float(input_tokens or 0)))
    fresh = max(0.0, float(input_tokens or 0) - cached)
    return (fresh * AI_PRICE_INPUT + cached * AI_PRICE_CACHED + max(0.0, float(output_tokens or 0)) * AI_PRICE_OUTPUT) / 1e6


# Ask's agent: a step that would send more than this many tokens (read_all over everything in scope, collect's
# email reading past its own budget) is not run until the user presses Continue under its estimate.
AGENT_AUTO_TOKENS = _bounded(_int("PSTV_AGENT_AUTO_TOKENS", 400_000), 1_000, 100_000_000)
# The Moderate / In depth choice: gone (Ask always lets the AI decide). On (1): a new ask may still be started In
# depth through the API, the old path old stored asks keep (its tests turn it on).
ASK_DEPTH_CHOICE = _int("PSTV_ASK_DEPTH_CHOICE", 0) != 0
AI_CONFIRM_COST = _float("PSTV_AI_CONFIRM_COST", 0.25)   # Moderate: a read costing more waits for Start
# Reading calls one ask sends at once on a paid plan (the free plan always sends one at a time).
AI_CONCURRENCY = _bounded(_int("PSTV_AI_CONCURRENCY", 3), 1, 6)
# collect (every record of a kind, collect.py): the tokens one call may spend without asking (input and output;
# past it the best-ranked sources are read and "continue" reads the rest), the data tokens of one extraction
# request, and how many requests it sends at once when the job's call path is thread-safe.
# A list that left sources unread offers to read them (Continue) only up to this cost; above it the answer says what was
# not read instead.
ASK_OFFER_USD = _bounded(_float("PSTV_ASK_OFFER_USD", 1.0), 0.0, 1000.0)
COLLECT_AUTO_TOKENS = _bounded(_int("PSTV_COLLECT_AUTO_TOKENS", 400_000), 0, 100_000_000)
COLLECT_BATCH_TOKENS = _bounded(_int("PSTV_COLLECT_BATCH_TOKENS", 6_000), 500, 100_000)
COLLECT_PARALLEL = _bounded(_int("PSTV_COLLECT_PARALLEL", 4), 1, 8)
# The AI reads every question first and says what to search for (PLAN); the word rules answer only when the AI
# service is off or cannot be reached. 0: the rules first, as before (the tests of the rules set this).
ASK_AI_FIRST = _int("PSTV_ASK_AI_FIRST", 1) != 0
# A question answered in words: the AI searches, counts and reads the emails itself, step by step (askagent),
# instead of one answer from the best-matching conversations. Off (0): the one-request answer.
ASK_AGENT = _int("PSTV_ASK_AGENT", 1) != 0
# The old answer check: an answer sent back once to the AI to repair values no email showed, then those values left
# out ("Not stated", rows dropped) and notes added. Off (the default): the AI's answer is shown exactly as it wrote
# it, whole; the check never changes or delays it (owner, 2026-12-17). On: the old path, kept for its tests.
ASK_CHECK_REPAIR = _int("PSTV_ASK_CHECK_REPAIR", 0) != 0
AI_QUEUE_MAX = _bounded(_int("PSTV_AI_QUEUE_MAX", 30), 1, 100)
# On the office site, one browser, or one network address, may use at most this share of the day's AI allowance
# (tokens and requests, over a rolling 24 hours), so one person cannot use it up for everyone. 1 = no limit.
ASK_USER_SHARE = _bounded(_float("PSTV_ASK_USER_SHARE", 0.4), 0.01, 1.0)
AI_SLICE_SECONDS = _bounded(_int("PSTV_AI_SLICE_SECONDS", 300), 30, 3600)
ASK_MIN_MINUTES = _bounded(_int("PSTV_ASK_MIN_MINUTES", 5), 0, 600)

# The search index Ask needs, built once per mailbox (attachment text, skills, people).
# Started as soon as the file is read, while the person looks at the mailbox (it uses no AI); 0: when Ask is opened.
PREINDEX_EARLY = _int("PSTV_PREINDEX_EARLY", 1) != 0
PREINDEX_PARALLEL = _bounded(_int("PSTV_PREINDEX_PARALLEL", 1), 1, 8)
PREINDEX_WORKERS = _bounded(_int("PSTV_PREINDEX_WORKERS", 0), 0, 16)          # 0 = one less than the CPUs, 4 at most
DOC_SECONDS = _bounded(_float("PSTV_DOC_SECONDS", 20), 1.0, 600.0)             # per attachment
DOC_MEMORY_GB = _bounded(_float("PSTV_DOC_MEMORY_GB", 1), 0.0, 64.0)           # Linux only; 0 = no limit
PREINDEX_PDF_PAGES = _bounded(_int("PSTV_PREINDEX_PDF_PAGES", 6), 1, 60)
# OCR of pictures and scanned pages while the index is built, used only when a `tesseract` program is on PATH (the
# Docker image may add it). PSTV_OCR=0 turns it off; PSTV_OCR_SECONDS is the OCR time allowed per file.
OCR = os.environ.get("PSTV_OCR", "1").strip().lower() not in ("0", "off", "false", "no")
OCR_SECONDS = _bounded(_float("PSTV_OCR_SECONDS", 60), 1.0, 600.0)

# Tracebacks in the ask and index children. Honoured only in local mode; the parent decides and passes it on.
ASK_DEBUG = os.environ.get("PSTV_ASK_DEBUG", "0") == "1"

ASK_PRIVACY_TEXT = ("Ask sends the text of matching emails and attachments to Groq, an outside AI service, so it "
                    "can read them (In depth: the whole mailbox, after you see what it costs). ID "
                    "numbers such as SSNs, dates of birth and bank or card numbers are hidden first; names, emails, "
                    "phone numbers, rates and dates are sent. Nothing is sent until you ask a question.")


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


def ai_base_url_ok(url: str) -> bool:
    """The AI service address must be plain https (no user name, password, query or fragment).
    Tests may also use http to this computer, through _ALLOW_LOOPBACK_HTTP."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        _ = parts.port   # raises ValueError for a port that is not a number
    except ValueError:
        return False
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        return False
    if parts.scheme == "https":
        return True
    return _ALLOW_LOOPBACK_HTTP and parts.scheme == "http" and host in LOOPBACK_NAMES


_ask_off_logged: set[str] = set()


def _ask_off_reason() -> str | None:
    if not _GROQ_KEY:
        return "no_key"
    if AI_PROVIDER != "groq":
        return "Ask is off: PSTV_AI_PROVIDER must be groq."
    if not ai_base_url_ok(GROQ_BASE_URL):
        return "Ask is off: PSTV_GROQ_BASE_URL must start with https://."
    return None


def ask_enabled() -> bool:
    """True when Ask can run: a key is set, the provider is groq and the service address is https.
    A wrong setting is logged once (never the key or the address)."""
    reason = _ask_off_reason()
    if reason and reason != "no_key" and reason not in _ask_off_logged:
        _ask_off_logged.add(reason)
        logging.getLogger("pstviewer.ask").warning(reason)
    return reason is None


def ask_info() -> dict:
    """The "ask" block of /api/config. Never contains the key."""
    return {"enabled": ask_enabled(), "needs_code": bool(ASK_CODE), "provider": "Groq", "model": GROQ_MODEL,
            "privacy": ASK_PRIVACY_TEXT}
