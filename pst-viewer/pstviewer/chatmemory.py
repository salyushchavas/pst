"""A chat's own memory layers (stage 2b), kept as more tables in the chat's workspace.db next to its result sets
(workspace.py, L2), so they are private to the chat and removed with it:

- L5 calculations (`mem_calcs`): every computation a tool ran (sql, python, ...): the code or query text, its inputs
  as result-set ids with their content hashes (plus any other named input with a hash, such as the dataset stamp),
  its outputs (result sets with their hashes, or a JSON value), stdout, status and time. The same kind + code +
  params over inputs with the same content hashes is found again by key (find_calc), so it is reused instead of run
  again, but only while every output it made still exists with the same content.
- L6 working memory (`mem_steps`, `mem_ask_state`): per ask, every tool call with its FULL result (stored as it
  was, never summarised; the AI sees a preview) and the ask's step state, so later steps of the ask re-read a result
  by id and an ask resumes after a crash or a "continue".
- L7 conversation (`mem_turns`): every user message and assistant answer exactly as written, with the result sets,
  files and charts it referred to.
- `mem_chat_fts`: FTS5 over the turns, the calculations and the result-set catalog (recall searches it only for
  this chat, so another chat's turns are never returned).

Every write is its own short transaction on this module's own connection (never the Workspace's, which a
ResultWriter may hold for a long write), committed before the call returns. Opening a file that is set up and
every read take no write lock, so they never wait behind a ResultWriter; a reader's open of a file that still needs
setting up (made by the workspace alone, or of an older version) while it is being written is a read-only view
(open_schema) instead of a wait. Writes do wait for the lock (up to BUSY_MS, then MemoryBusy). No AI here; logs carry ids and counts,
never text. The session-wide layers (L3 facts, L4 notes) and recall/brief are in memory.py."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import config, workspace

log = logging.getLogger("pstviewer.chatmemory")

CHAT_MEMORY_VERSION = 1
BUSY_MS = 30_000                     # how long a write waits for another writer of the same file

MAX_TURN_CHARS = 4_000_000           # one message or answer (a clear error past it; nothing is cut)
MAX_REFS_CHARS = 200_000             # the JSON of a turn's references
MAX_CODE_CHARS = 1_000_000           # a calculation's code or query
MAX_STDOUT_CHARS = 16 * 1024 ** 2
MAX_VALUE_JSON = 16 * 1024 ** 2      # a calculation's value output, as JSON
MAX_STEP_BYTES = 64 * 1024 ** 2      # one tool result kept whole in working memory
MAX_ARGS_CHARS = 1_000_000           # a tool call's arguments, as JSON
MAX_PREVIEW_CHARS = 200_000
MAX_STATE_BYTES = 16 * 1024 ** 2     # one ask-state value
MAX_LABEL = 200                      # ask ids, roles, tool names, kinds
MAX_INPUTS = 1_000                   # inputs or outputs of one calculation
FTS_CHARS = 20_000                   # text of one turn / calculation / result put in the search index

ROLES = ("user", "assistant")
STEP_STATES = ("running", "done", "error", "stopped")
CALC_STATES = ("ok", "error", "stopped")

SCHEMA = """
CREATE TABLE IF NOT EXISTS mem_turns(
  id INTEGER PRIMARY KEY,
  ask TEXT NOT NULL,
  role TEXT NOT NULL,
  seq INTEGER NOT NULL DEFAULT 0,
  text TEXT NOT NULL,
  refs TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'active',
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  UNIQUE(ask, role, seq));
CREATE TABLE IF NOT EXISTS mem_calcs(
  id INTEGER PRIMARY KEY,
  ckey TEXT NOT NULL,
  kind TEXT NOT NULL,
  code TEXT NOT NULL,
  params TEXT NOT NULL DEFAULT '{}',
  inputs TEXT NOT NULL DEFAULT '[]',
  outputs TEXT NOT NULL DEFAULT '[]',
  value TEXT,
  stdout TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,
  error TEXT NOT NULL DEFAULT '',
  ask TEXT NOT NULL DEFAULT '',
  started TEXT NOT NULL,
  finished TEXT NOT NULL,
  seconds REAL);
CREATE INDEX IF NOT EXISTS mem_calcs_key ON mem_calcs(ckey, status);
CREATE TABLE IF NOT EXISTS mem_steps(
  id INTEGER PRIMARY KEY,
  ask TEXT NOT NULL,
  seq INTEGER NOT NULL,
  tool TEXT NOT NULL,
  args TEXT NOT NULL DEFAULT '{}',
  result BLOB,
  rtype TEXT NOT NULL DEFAULT 'none',
  preview TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,
  error TEXT NOT NULL DEFAULT '',
  started TEXT NOT NULL,
  finished TEXT,
  UNIQUE(ask, seq));
CREATE TABLE IF NOT EXISTS mem_ask_state(
  ask TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT,
  updated TEXT NOT NULL,
  PRIMARY KEY(ask, key));
CREATE VIRTUAL TABLE IF NOT EXISTS mem_chat_fts USING fts5(body, layer UNINDEXED, oid UNINDEXED,
  tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS mem_fts_results(id INTEGER PRIMARY KEY);
"""
# mem_chat_fts rowids are fixed per layer (oid * 4 + slot) so a row is replaced or removed without a lookup
_SLOT = {"turn": 0, "result": 1, "calc": 2}


class MemoryStoreError(Exception):
    """A write or read the memory refuses (a bad id, a value past a cap, an unknown result set); the message can be
    told to the AI."""


class MemoryFull(MemoryStoreError):
    """A storage budget is reached: nothing more can be saved there (never cut silently)."""


class MemoryBusy(MemoryStoreError):
    """Another writer held the file past the busy timeout."""


# ------------------------------------------------------------------------------------------------ helpers
def now_iso() -> str:
    t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"


def text_key(s: str) -> str:
    """The exact-match key of a name, attribute or text value: Unicode NFKC, casefolded, whitespace collapsed.
    Punctuation and accents are kept ("Contoso, Inc." and "Contoso Inc" stay different; alias them)."""
    return " ".join(unicodedata.normalize("NFKC", str(s)).casefold().split())


def sha(*parts: Any) -> str:
    """A stable sha256 over JSON-encoded parts (the keys of facts, notes, calculations, batches)."""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     default=str).encode("utf-8", "surrogatepass")).hexdigest()


def content_hash(text: str | bytes) -> str:
    """sha256 of a text (or bytes): the prompt hash and source hash of notes, the hash of an outside input."""
    data = text if isinstance(text, bytes) else str(text).encode("utf-8", "surrogatepass")
    return hashlib.sha256(data).hexdigest()


def utf8_text(s: str, what: str) -> str:
    """s itself when SQLite can store it; a clear MemoryStoreError for text with a lone surrogate (which SQLite
    cannot bind as UTF-8), never a UnicodeEncodeError from deep inside a write."""
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        raise MemoryStoreError(f"{what} holds a broken character (a lone surrogate); it was not saved.") from None
    return s


def _label(v: Any, what: str, *, empty: bool = False) -> str:
    s = "" if v is None else str(v)
    if not s and not empty:
        raise MemoryStoreError(f"{what} is missing.")
    if len(s) > MAX_LABEL:
        raise MemoryStoreError(f"{what} is longer than {MAX_LABEL} characters.")
    return utf8_text(s, what)


def _text(v: Any, what: str, cap: int) -> str:
    if not isinstance(v, str):
        raise MemoryStoreError(f"{what} must be text.")
    if len(v) > cap:
        raise MemoryStoreError(f"{what} is longer than {cap:,} characters; it was not saved (nothing is cut).")
    return utf8_text(v, what)


def _json(v: Any, what: str, cap: int) -> str:
    try:
        s = json.dumps(v, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise MemoryStoreError(f"{what} is not plain JSON data ({type(exc).__name__}).") from None
    if len(s) > cap:
        raise MemoryStoreError(f"{what} is larger than {cap:,} characters as JSON; it was not saved.")
    return utf8_text(s, what)


# Data kept "exactly" (a step's full result, a calculation's value, an ask-state value): plain JSON is stored as
# plain JSON; anything JSON would change or refuse is stored in a typed encoding, tagged objects {"$t": type, "v": ...}
# (tuple, set, frozenset, bytes as base64, float nan/inf/-inf, and a dict whose keys are not all text, or that has
# a "$t" key itself, as its [key, value] pairs), so it comes back with the same types and values. Subclasses are
# kept as their base type (OrderedDict -> dict, a namedtuple -> tuple, an IntEnum -> int, numpy's float64 ->
# float). Anything else (an object, a date, a Decimal) is refused with a clear error.
_TAG = "$t"
_TYPED = ("tuple", "set", "frozenset", "bytes", "float", "dict")


def _typed(v: Any) -> Any:
    """v as JSON-native data, with tagged objects for what JSON would change."""
    if v is None or type(v) in (bool, str):
        return v
    if isinstance(v, str):
        return str.__str__(v)
    if isinstance(v, int):                  # bool is handled above (it cannot be subclassed)
        return int(v)
    if isinstance(v, float):
        v = float(v)
        if math.isfinite(v):
            return v
        return {_TAG: "float", "v": "nan" if math.isnan(v) else ("inf" if v > 0 else "-inf")}
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {_TAG: "bytes", "v": base64.b64encode(bytes(v)).decode("ascii")}
    if isinstance(v, list):
        return [_typed(x) for x in v]
    if isinstance(v, tuple):
        return {_TAG: "tuple", "v": [_typed(x) for x in v]}
    if isinstance(v, (set, frozenset)):
        items = [_typed(x) for x in v]
        try:
            items.sort(key=lambda x: json.dumps(x, sort_keys=True))     # a stable order (the same set, the same text)
        except (TypeError, ValueError):
            pass
        return {_TAG: "frozenset" if isinstance(v, frozenset) else "set", "v": items}
    if isinstance(v, dict):
        if all(type(k) is str for k in v) and _TAG not in v:
            return {k: _typed(x) for k, x in v.items()}
        return {_TAG: "dict", "v": [[_typed(k), _typed(x)] for k, x in v.items()]}
    raise TypeError(type(v).__name__)


def _untag(d: dict) -> Any:
    t = d.get(_TAG)
    if t is None or len(d) != 2 or "v" not in d or t not in _TYPED:
        return d
    v = d["v"]
    if t == "tuple":
        return tuple(v)
    if t == "set":
        return set(v)               # members and keys were hashable when stored, and come back as the same types
    if t == "frozenset":
        return frozenset(v)
    if t == "bytes":
        return base64.b64decode(v)
    if t == "float":
        return float(v)
    return {k: x for k, x in v}


def _tjson(v: Any, what: str, cap: int) -> str:
    """v as text that _tloads turns back into the same data (plain JSON when JSON keeps it exactly)."""
    try:
        s = json.dumps(v, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        # JSON kept it exactly when it reads back equal (a tuple reads back as a list, which is not equal; an int
        # key as text; True/1 and 1.0/1 keep their JSON types); a "$t" anywhere takes the typed path, so stored
        # text never holds an untagged "$t" key
        plain = '"' + _TAG + '"' not in s and json.loads(s) == v
    except (TypeError, ValueError, RecursionError):
        plain = False
    if not plain:
        try:
            s = json.dumps(_typed(v), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except TypeError as exc:
            raise MemoryStoreError(f"{what} holds a {str(exc)[:60]} value, which cannot be kept exactly; give it as "
                                   "text, numbers, lists or dicts.") from None
        except (ValueError, RecursionError):
            raise MemoryStoreError(f"{what} is nested too deeply (or refers to itself); it was not saved.") from None
    if len(s) > cap:
        raise MemoryStoreError(f"{what} is larger than {cap:,} characters as JSON; it was not saved.")
    return utf8_text(s, what)


def _tloads(s: str | None) -> Any:
    if s is None:
        return None
    if '"' + _TAG + '"' not in s:
        return json.loads(s)
    return json.loads(s, object_hook=_untag)


_STOP = frozenset("""a an and are as at be been but by can could did do does for from get give had has have how
i if in into is it its let me my of on or our please show so tell than that the their them then there these they
this those to us was we were what when where which who whom why will with would you your""".split())
MAX_QUERY_TERMS = 24
PREFIX_FROM = 4
_WORD = re.compile(r"\w+", re.UNICODE)


def fts_query(text: str | None) -> str | None:
    """An FTS5 MATCH expression for free text from a user or the AI: its words, each quoted as a phrase (so AND, OR,
    NOT, NEAR, *, ^, column filters and quotes in the text are plain words, never FTS syntax), joined by OR (BM25 ranks
    rows matching more of them higher); words of 4 or more characters match as prefixes. Common words are dropped
    unless nothing else is left. None when the text has no word at all."""
    if not text:
        return None
    words: list[str] = []
    seen: set[str] = set()
    for w in _WORD.findall(unicodedata.normalize("NFKC", str(text)[:20_000]).casefold()):
        w = w.strip("_")
        if not w or w in seen:
            continue
        seen.add(w)
        words.append(w)
    kept = [w for w in words if w not in _STOP and (len(w) > 1 or w.isdigit())] or words
    kept = kept[:MAX_QUERY_TERMS]
    if not kept:
        return None
    # words of PREFIX_FROM letters or more also match longer forms ("invoice" finds "invoices")
    return " OR ".join('"' + w.replace('"', '""') + '"' + ("*" if len(w) >= PREFIX_FROM else "") for w in kept)


def query_words(match: str) -> list[tuple[str, bool]]:
    """(word, is_prefix) of an fts_query() expression (for scoring how much of the query a row has)."""
    out = []
    for term in match.split(" OR "):
        prefix = term.endswith("*")
        out.append((term.rstrip("*")[1:-1].replace('""', '"'), prefix))
    return out


def is_busy(exc: BaseException) -> bool:
    """SQLite's "database is locked" / "busy": another connection holds the write lock."""
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc) or "busy" in str(exc))


def retry_locked(fn, seconds: float | None = None):
    """Run fn, again while SQLite says locked/busy without waiting itself (switching a new file to WAL while
    another connection opens it, a schema statement racing another opener), up to `seconds` (BUSY_MS)."""
    deadline = time.monotonic() + (BUSY_MS / 1000 if seconds is None else seconds)
    while True:
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if not is_busy(exc) or time.monotonic() > deadline:
                raise
            time.sleep(0.02)


_SCHEMA_NAME = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?(?:TABLE|INDEX)\s+IF\s+NOT\s+EXISTS\s+(\w+)", re.I)


def schema_ready(conn: sqlite3.Connection, script: str, versions: dict[str, int],
                 seed: dict[str, str] | None = None) -> bool:
    """True when every table and index of the script exists and meta holds each version key at least at its
    version (and each seed key): found by READING only, so opening a file that is already set up never takes the
    write lock (a reader never waits behind a writer, as WAL allows)."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','index')")}
    if not set(_SCHEMA_NAME.findall(script)) <= have or "meta" not in have:
        return False
    keys = list(versions) + list(seed or {})
    stored = dict(conn.execute(f"SELECT key, value FROM meta WHERE key IN ({','.join('?' * len(keys))})",
                               keys).fetchall()) if keys else {}
    for k, v in versions.items():
        try:
            if int(stored.get(k) or 0) < int(v):
                return False
        except (TypeError, ValueError):
            return False
    return all(k in stored for k in (seed or {}))


def ensure_schema(conn: sqlite3.Connection, script: str, versions: dict[str, int], *,
                  seed: dict[str, str] | None = None, migrate=None, busy_ms: int | None = None) -> None:
    """Set up the file only when schema_ready says it is not: then the caller's migrate(conn, stored meta) (it
    must skip tables that do not exist yet), the script (CREATE ... IF NOT EXISTS) and the meta rows, in ONE write
    transaction, retried while another opener holds the lock. versions: meta keys raised to these values; seed:
    meta keys written only when absent (another module's key, such as the workspace's own version). A lock held
    past busy_ms (BUSY_MS when None; 0: not waited for at all) is MemoryBusy."""
    if schema_ready(conn, script, versions, seed):
        return

    def run() -> None:
        try:
            conn.execute("BEGIN IMMEDIATE")
            if schema_ready(conn, script, versions, seed):     # another opener finished it meanwhile
                conn.execute("COMMIT")
                return
            stored = {}
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                stored = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            if migrate is not None:
                migrate(conn, stored)           # first: the script's new indexes may need the columns it adds
            for stmt in _statements(script):
                conn.execute(stmt)
            for k, v in (seed or {}).items():
                conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES(?, ?)", (k, str(v)))
            for k, v in versions.items():
                conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                             "value=excluded.value WHERE CAST(meta.value AS INTEGER) < CAST(excluded.value AS INTEGER)",
                             (k, str(v)))
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    try:
        if busy_ms is not None:
            conn.execute(f"PRAGMA busy_timeout={max(0, int(busy_ms))}")
        try:
            retry_locked(run, None if busy_ms is None else max(0, int(busy_ms)) / 1000)
        finally:
            if busy_ms is not None:
                conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")
    except sqlite3.OperationalError as exc:
        if is_busy(exc):
            raise MemoryBusy("The memory is busy with another write; try again.") from None
        raise


_CREATE_TABLE = re.compile(r"\s*CREATE\s+(VIRTUAL\s+)?TABLE\s+IF\s+NOT\s+EXISTS\s+(\w+)", re.I)


def open_schema(conn: sqlite3.Connection, script: str, versions: dict[str, int], *, own: str,
                seed: dict[str, str] | None = None, migrate=None, wait: bool = True) -> list[str]:
    """Open a file for use: [] when it is set up (already, or now). wait=True (a writer's open): set it up,
    waiting up to BUSY_MS (MemoryBusy past it). wait=False (a reader's open): set it up only when the write lock is
    free at once; when it is not (a ResultWriter's long write, another batch), the file is not touched and the
    tables it lacks are made as empty TEMP tables of this connection that shadow the main ones (they need no lock
    and vanish with it), so every read works and finds nothing there. When the file is at an older version (a
    migration is due), all of `own` (this module's part of the script) is shadowed, so reads never meet tables of
    an older shape. Returns the shadowed names; the caller sets the file up (unshadow + ensure_schema) before its
    first write."""
    if schema_ready(conn, script, versions, seed):
        return []
    if wait:
        ensure_schema(conn, script, versions, seed=seed, migrate=migrate)
        return []
    try:
        ensure_schema(conn, script, versions, seed=seed, migrate=migrate, busy_ms=0)
        return []
    except MemoryBusy:
        pass
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    stored: dict = {}
    if "meta" in have:
        keys = list(versions)
        stored = dict(conn.execute(f"SELECT key, value FROM meta WHERE key IN ({','.join('?' * len(keys))})",
                                   keys).fetchall()) if keys else {}
    outdated = False
    for k, v in versions.items():
        try:
            outdated |= int(stored.get(k) or 0) < int(v)
        except (TypeError, ValueError):
            outdated = True
    own_tables = {m.group(2) for m in map(_CREATE_TABLE.match, _statements(own)) if m}
    shadowed = []
    for stmt in _statements(script):
        m = _CREATE_TABLE.match(stmt)
        if not m:
            continue                                    # indexes: an empty shadow table needs none
        name = m.group(2)
        if name in have and not (outdated and name in own_tables):
            continue
        if m.group(1):
            sql = _CREATE_TABLE.sub(f"CREATE VIRTUAL TABLE IF NOT EXISTS temp.{name}", stmt, count=1)
        else:
            sql = _CREATE_TABLE.sub(f"CREATE TEMP TABLE IF NOT EXISTS {name}", stmt, count=1)
        conn.execute(sql)
        shadowed.append(name)
    return shadowed


def drop_shadows(conn: sqlite3.Connection, names: Sequence[str]) -> None:
    for name in names:
        conn.execute(f"DROP TABLE IF EXISTS temp.{name}")


def main_tables(conn: sqlite3.Connection) -> set[str]:
    """Tables of the file itself (not this connection's TEMP shadows)."""
    return {r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}


def _statements(script: str) -> list[str]:
    """The statements of a schema script, one by one (sqlite3.complete_statement finds where each ends)."""
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def _connect(path: Path, *, create: bool) -> sqlite3.Connection:
    """A connection in WAL mode (switching a new file costs one write; an existing WAL file is only read). A
    lock held past the busy timeout while opening is MemoryBusy."""
    try:
        return _connect_raw(path, create=create)
    except sqlite3.OperationalError as exc:
        if is_busy(exc):
            raise MemoryBusy("The memory is busy with another write; try again.") from None
        raise


def _connect_raw(path: Path, *, create: bool) -> sqlite3.Connection:
    uri = "file:" + urllib.parse.quote(str(Path(path).resolve())) + ("?mode=rwc" if create else "?mode=rw")
    conn = sqlite3.connect(uri, uri=True, timeout=BUSY_MS / 1000, isolation_level=None, check_same_thread=False)
    try:
        conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")

        def wal() -> None:
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")

        retry_locked(wal)
        # FULL: a write is on disk when the call returns, even across a power cut (memory writes are small)
        conn.execute("PRAGMA synchronous=FULL")
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def _transaction(conn: sqlite3.Connection, lock: threading.RLock, *,
                 busy_ms: int | None = None) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT: short, one writer at a time across processes, committed before returning.
    busy_ms: wait at most this long for another writer (0: not at all) instead of BUSY_MS, for best-effort writes
    a reader makes (a cache, the lazy search index, a clean-up) that must never wait behind a long write."""
    with lock:
        try:
            if busy_ms is not None:
                conn.execute(f"PRAGMA busy_timeout={max(0, int(busy_ms))}")
            try:
                conn.execute("BEGIN IMMEDIATE")
            finally:
                if busy_ms is not None:
                    conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")
        except sqlite3.OperationalError as exc:
            if is_busy(exc):
                raise MemoryBusy("The memory is busy with another write; try again.") from None
            raise
        try:
            yield conn
            conn.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            if "full" in str(exc):
                raise MemoryFull("The disk is full, so nothing more can be saved in memory right now.") from None
            raise
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def disk_room(folder: Path) -> int:
    """Bytes free on the disk of this folder, less the app's reserve."""
    try:
        return shutil.disk_usage(folder).free - int(config.DISK_RESERVE_GB * config.GB)
    except OSError:
        return 1 << 40


# ------------------------------------------------------------------------------------------------ pending clean-ups
# A deleted ask's (or chat's) memory clean-up that could not run at once (its file was busy) is recorded as an empty
# marker file named by ids only, <session>/memory/pending/ask~<chat>~<ask> or chat~<chat>, and finished at the next
# open of that chat's (or the session's) memory. Files, not rows: recording one never waits on a SQLite lock.
PENDING_DIR = "pending"
_PENDING_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def pending_dir(session_dir: Path) -> Path:
    return Path(session_dir) / "memory" / PENDING_DIR


def mark_pending(session_dir: Path, kind: str, chat: str, ask: str = "") -> Path | None:
    """Record a clean-up to finish later (kind "ask" with its ask id, or "chat"); None when the ids are not ids."""
    if not (workspace.valid_chat_id(chat) and (kind == "chat" or _PENDING_ID.match(ask or ""))):
        return None
    folder = pending_dir(session_dir)
    try:
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / (f"ask~{chat}~{ask}" if kind == "ask" else f"chat~{chat}")
        path.touch(mode=0o600, exist_ok=True)
        return path
    except OSError:
        return None


def pending_asks(session_dir: Path, chat: str) -> list[tuple[Path, str]]:
    """(marker, ask id) of this chat's pending ask clean-ups (one stat when there are none)."""
    folder = pending_dir(session_dir)
    if not folder.is_dir():
        return []
    out = []
    try:
        for p in folder.iterdir():
            kind, _, rest = p.name.partition("~")
            c, _, ask = rest.partition("~")
            if kind == "ask" and c == chat and _PENDING_ID.match(ask):
                out.append((p, ask))
    except OSError:
        return []
    return sorted(out)


# ------------------------------------------------------------------------------------------------ records
@dataclass
class Turn:
    id: int
    ask: str
    role: str
    seq: int
    text: str
    refs: dict
    status: str
    created: str
    updated: str

    @property
    def ref(self) -> str:
        return f"turn:{self.id}"


@dataclass
class Step:
    id: int
    ask: str
    seq: int
    tool: str
    args: Any
    result: Any
    rtype: str
    preview: str
    state: str
    error: str
    started: str
    finished: str | None

    @property
    def ref(self) -> str:
        return f"step:{self.id}"


@dataclass
class Calc:
    id: int
    key: str
    kind: str
    code: str
    params: dict
    inputs: list[dict]
    outputs: list[dict]
    value: Any
    stdout: str
    status: str
    error: str
    ask: str
    started: str
    finished: str
    seconds: float | None
    reused: bool = field(default=False, compare=False)

    @property
    def ref(self) -> str:
        return f"calc:{self.id}"


def _turn(r: tuple) -> Turn:
    return Turn(id=r[0], ask=r[1], role=r[2], seq=r[3], text=r[4], refs=json.loads(r[5] or "{}"), status=r[6],
                created=r[7], updated=r[8])


_TURN_COLS = "id, ask, role, seq, text, refs, status, created, updated"
_STEP_COLS = "id, ask, seq, tool, args, result, rtype, preview, state, error, started, finished"
_CALC_COLS = ("id, ckey, kind, code, params, inputs, outputs, value, stdout, status, error, ask, started, finished, "
              "seconds")


def _step(r: tuple) -> Step:
    rtype, raw = r[6], r[5]
    if raw is None:
        result = None
    elif rtype == "json":
        result = _tloads(raw)
    elif rtype == "bytes":
        result = bytes(raw)
    elif rtype == "text":
        result = raw
    else:
        result = None
    return Step(id=r[0], ask=r[1], seq=r[2], tool=r[3], args=json.loads(r[4] or "null"), result=result, rtype=rtype,
                preview=r[7], state=r[8], error=r[9], started=r[10], finished=r[11])


def _calc(r: tuple) -> Calc:
    return Calc(id=r[0], key=r[1], kind=r[2], code=r[3], params=json.loads(r[4] or "{}"),
                inputs=json.loads(r[5] or "[]"), outputs=json.loads(r[6] or "[]"),
                value=_tloads(r[7]), stdout=r[8], status=r[9], error=r[10],
                ask=r[11], started=r[12], finished=r[13], seconds=r[14])


# ------------------------------------------------------------------------------------------------ the store
class ChatMemory:
    """One chat's L5-L7 layers in its workspace.db. Open with ChatMemory.open(session_dir, chat_id)."""

    def __init__(self, session_dir: Path, chat_id: str, *, create: bool = True):
        self.session_dir = Path(session_dir)
        self.chat_id = chat_id
        self.dir = workspace.chat_dir(self.session_dir, chat_id)        # validates the id
        self.path = self.dir / workspace.WORKSPACE_FILE
        if not create and not self.path.exists():
            raise FileNotFoundError("This chat has no workspace yet.")
        if create:
            (self.session_dir / workspace.CHATS_DIR).mkdir(mode=0o700, exist_ok=True)
            self.dir.mkdir(mode=0o700, exist_ok=True)
        self.conn = _connect(self.path, create=create)
        self._lock = threading.RLock()
        try:
            # the workspace's own tables too, so whichever opens the file first makes a complete one; a file
            # already set up is only read here (no write lock: a ResultWriter may hold it for a long write). A
            # reader's open (create=False) never waits to set a file up: busy -> read-only view (see open_schema)
            self._shadowed = open_schema(self.conn, *self._schema(), own=SCHEMA, wait=create,
                                         seed={"version": str(int(workspace.SCHEMA_VERSION))})
        except Exception:
            self.conn.close()
            raise
        if self._shadowed:
            log.info("chat %s: memory opened read-only (being written; set up at the first write)", chat_id[:6])
        self.finish_pending()

    @staticmethod
    def _schema() -> tuple[str, dict]:
        return workspace.SCHEMA + SCHEMA, {"memory_version": CHAT_MEMORY_VERSION}

    @property
    def read_only(self) -> bool:
        """True while this connection sees the file through empty shadows (it was busy and not yet set up for
        memory when opened to read): reads work and find no turns, steps or calculations; the first write sets the
        file up (waiting for the lock as every write does)."""
        return bool(self._shadowed)

    def _writable(self, busy_ms: int | None = None) -> None:
        """Before a write on a read-only view: set the file up (waiting at most busy_ms, BUSY_MS when None) and drop
        the shadows; MemoryBusy (the view stays read-only) when the lock stays held."""
        if not self._shadowed:
            return
        with self._lock:
            if not self._shadowed:
                return
            script, versions = self._schema()
            drop_shadows(self.conn, self._shadowed)
            try:
                ensure_schema(self.conn, script, versions, seed={"version": str(int(workspace.SCHEMA_VERSION))},
                              busy_ms=busy_ms)
            except BaseException:
                self._shadowed = open_schema(self.conn, script, versions, own=SCHEMA, wait=False,
                                             seed={"version": str(int(workspace.SCHEMA_VERSION))})
                raise
            self._shadowed = []

    @classmethod
    def open(cls, session_dir: Path, chat_id: str, *, create: bool = True) -> "ChatMemory | None":
        """The chat's memory; None when create is False and the chat has no workspace file. create=False never waits
        for a writer (a file not yet set up for memory and busy is opened read-only: see read_only)."""
        try:
            return cls(session_dir, chat_id, create=create)
        except FileNotFoundError:
            return None

    def finish_pending(self, busy_ms: int = 0) -> int:
        """Finish the clean-ups of deleted asks that could not run when they were deleted (the file was busy):
        recorded as marker files by memory.ask_removed, done here at the next open without waiting (still busy:
        left for the next one). Returns how many were finished."""
        done = 0
        for marker, aid in pending_asks(self.session_dir, self.chat_id):
            try:
                self.drop_ask(aid, busy_ms=busy_ms)
            except (MemoryStoreError, sqlite3.Error):
                continue
            try:
                marker.unlink()
            except OSError:
                pass
            done += 1
        if done:
            log.info("chat %s: %d pending ask clean-ups finished", self.chat_id[:6], done)
        return done

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "ChatMemory":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _write(self):
        """A write transaction, refused first when the chat's storage budget or the disk is full."""
        used = workspace._tree_bytes(self.dir)
        if used >= workspace.MAX_CHAT_BYTES:
            raise MemoryFull(f"This chat has reached its storage budget ({workspace.MAX_CHAT_BYTES // 1024 ** 3} GB);"
                             " nothing more can be saved in it. Start a new chat.")
        if disk_room(self.dir) <= 0:
            raise MemoryFull("The disk is nearly full, so nothing more can be saved in memory right now.")
        self._writable()
        return _transaction(self.conn, self._lock)

    def _fts_put(self, layer: str, oid: int, body: str) -> None:
        rowid = oid * 4 + _SLOT[layer]
        self.conn.execute("DELETE FROM mem_chat_fts WHERE rowid=?", (rowid,))
        if body.strip():
            self.conn.execute("INSERT INTO mem_chat_fts(rowid, body, layer, oid) VALUES(?,?,?,?)",
                              (rowid, body[:FTS_CHARS], layer, oid))

    def _fts_drop(self, layer: str, oid: int) -> None:
        self.conn.execute("DELETE FROM mem_chat_fts WHERE rowid=?", (oid * 4 + _SLOT[layer],))

    # -------------------------------------------------------------------------------------------- L7 turns
    def add_turn(self, ask: str, role: str, text: str, refs: dict | None = None, *, seq: int = 0) -> Turn:
        """Keep one message or answer exactly. The key is (ask, role, seq): writing it again with the same text is a
        no-op (a resumed ask), with new text it replaces it (the ask's answer was written again). refs: what the
        turn referred to, e.g. {"results": [names], "files": [...], "charts": [...]} (lists of strings)."""
        ask = _label(ask, "The ask id")
        if role not in ROLES:
            raise MemoryStoreError(f"A turn's role is one of {', '.join(ROLES)}.")
        text = _text(text, "The message", MAX_TURN_CHARS)
        refs = refs or {}
        if not isinstance(refs, dict) or not all(isinstance(k, str) and isinstance(v, list)
                                                 and all(isinstance(x, str) for x in v) for k, v in refs.items()):
            raise MemoryStoreError("A turn's refs are {kind: [names]} (lists of text).")
        refs_text = _json(refs, "A turn's refs", MAX_REFS_CHARS)
        seq = int(seq)
        now = now_iso()
        with self._write() as c:
            old = c.execute(f"SELECT {_TURN_COLS} FROM mem_turns WHERE ask=? AND role=? AND seq=?",
                            (ask, role, seq)).fetchone()
            if old is not None and old[4] == text and old[5] == refs_text:
                return _turn(old)
            if old is None:
                tid = c.execute("INSERT INTO mem_turns(ask, role, seq, text, refs, created, updated) "
                                "VALUES(?,?,?,?,?,?,?)", (ask, role, seq, text, refs_text, now, now)).lastrowid
            else:
                tid = old[0]
                c.execute("UPDATE mem_turns SET text=?, refs=?, updated=? WHERE id=?", (text, refs_text, now, tid))
            status = old[6] if old is not None else "active"
            if status == "active":
                self._fts_put("turn", tid, text)
            row = c.execute(f"SELECT {_TURN_COLS} FROM mem_turns WHERE id=?", (tid,)).fetchone()
        return _turn(row)

    def turn(self, tid: int) -> Turn | None:
        r = self.conn.execute(f"SELECT {_TURN_COLS} FROM mem_turns WHERE id=?", (int(tid),)).fetchone()
        return _turn(r) if r else None

    def turns(self, ask: str | None = None, *, include_forgotten: bool = False, last: int | None = None) -> list[Turn]:
        """The chat's turns in the order they were first written (one ask's when given; the last N when given)."""
        where, args = [], []
        if ask is not None:
            where.append("ask=?")
            args.append(ask)
        if not include_forgotten:
            where.append("status='active'")
        sql = f"SELECT {_TURN_COLS} FROM mem_turns" + (" WHERE " + " AND ".join(where) if where else "")
        if last is not None:
            rows = self.conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, max(0, int(last)))).fetchall()
            return [_turn(r) for r in reversed(rows)]
        return [_turn(r) for r in self.conn.execute(sql + " ORDER BY id", args)]

    def forget_turns(self, ids: Sequence[int]) -> dict:
        """Soft delete by exact id: the text stays, but recall and the brief no longer see it."""
        out = {"forgotten": [], "already": [], "unknown": []}
        if self._shadowed and "mem_turns" not in main_tables(self.conn):
            out["unknown"] = [f"turn:{t}" for t in ids]        # the file has no turns at all yet
            return out
        self._writable()
        with _transaction(self.conn, self._lock) as c:       # allowed even when the chat is full
            for tid in ids:
                r = c.execute("SELECT status FROM mem_turns WHERE id=?", (int(tid),)).fetchone()
                if r is None:
                    out["unknown"].append(f"turn:{tid}")
                elif r[0] == "forgotten":
                    out["already"].append(f"turn:{tid}")
                else:
                    c.execute("UPDATE mem_turns SET status='forgotten', updated=? WHERE id=?", (now_iso(), int(tid)))
                    self._fts_drop("turn", int(tid))
                    out["forgotten"].append(f"turn:{tid}")
        return out

    # -------------------------------------------------------------------------------------------- L6 working memory
    def start_step(self, ask: str, seq: int, tool: str, args: Any = None) -> Step:
        """A tool call begins (state running). Starting the same (ask, seq) again, as a resumed ask does, resets it."""
        ask, tool = _label(ask, "The ask id"), _label(tool, "The tool name")
        args_text = _json(args, "The tool's arguments", MAX_ARGS_CHARS)
        with self._write() as c:
            c.execute("INSERT INTO mem_steps(ask, seq, tool, args, result, rtype, preview, state, error, started, "
                      "finished) VALUES(?,?,?,?,NULL,'none','','running','',?,NULL) ON CONFLICT(ask, seq) DO UPDATE "
                      "SET tool=excluded.tool, args=excluded.args, result=NULL, rtype='none', preview='', "
                      "state='running', error='', started=excluded.started, finished=NULL",
                      (ask, int(seq), tool, args_text, now_iso()))
            row = c.execute(f"SELECT {_STEP_COLS} FROM mem_steps WHERE ask=? AND seq=?", (ask, int(seq))).fetchone()
        return _step(row)

    def finish_step(self, ask: str, seq: int, result: Any, *, preview: str = "", state: str = "done",
                    error: str = "", tool: str | None = None, args: Any = None) -> Step:
        """The tool call's FULL result is kept as it is: text, bytes, or data (returned by step() with the same
        types and values: plain JSON as JSON, and tuples, sets, bytes, NaN/inf and non-text dict keys in a typed
        encoding, see _tjson; other objects are refused clearly). A step that was never started is recorded whole
        (tool required then)."""
        ask = _label(ask, "The ask id")
        if state not in STEP_STATES or state == "running":
            raise MemoryStoreError("A finished step's state is done, error or stopped.")
        if result is None:
            raw, rtype = None, "none"
        elif isinstance(result, str):
            raw, rtype = utf8_text(result, "The tool result"), "text"
            if len(result) > MAX_STEP_BYTES:
                raise MemoryFull(f"A tool result larger than {MAX_STEP_BYTES // 1024 ** 2} MB is not kept in working "
                                 "memory; save it as a result set instead.")
        elif isinstance(result, (bytes, bytearray, memoryview)):
            raw, rtype = bytes(result), "bytes"
            if len(raw) > MAX_STEP_BYTES:
                raise MemoryFull(f"A tool result larger than {MAX_STEP_BYTES // 1024 ** 2} MB is not kept in working "
                                 "memory; save it as a result set instead.")
        else:
            raw, rtype = _tjson(result, "The tool result", MAX_STEP_BYTES), "json"
        preview = _text(preview or "", "The preview", MAX_PREVIEW_CHARS)
        error = _text(error or "", "The error", MAX_PREVIEW_CHARS)
        now = now_iso()
        with self._write() as c:
            have = c.execute("SELECT id FROM mem_steps WHERE ask=? AND seq=?", (ask, int(seq))).fetchone()
            if have is None:
                tool = _label(tool, "The tool name")
                c.execute("INSERT INTO mem_steps(ask, seq, tool, args, started) VALUES(?,?,?,?,?)",
                          (ask, int(seq), tool, _json(args, "The tool's arguments", MAX_ARGS_CHARS), now))
            c.execute("UPDATE mem_steps SET result=?, rtype=?, preview=?, state=?, error=?, finished=? "
                      "WHERE ask=? AND seq=?", (raw, rtype, preview, state, error, now, ask, int(seq)))
            row = c.execute(f"SELECT {_STEP_COLS} FROM mem_steps WHERE ask=? AND seq=?", (ask, int(seq))).fetchone()
        return _step(row)

    def record_step(self, ask: str, seq: int, tool: str, args: Any, result: Any, **kw) -> Step:
        """start_step + finish_step in one call (a tool that ran to the end)."""
        self.start_step(ask, seq, tool, args)
        return self.finish_step(ask, seq, result, **kw)

    def step(self, sid: int) -> Step | None:
        """One step with its full result, by id (step:<id>)."""
        r = self.conn.execute(f"SELECT {_STEP_COLS} FROM mem_steps WHERE id=?", (int(sid),)).fetchone()
        return _step(r) if r else None

    def steps(self, ask: str, *, with_results: bool = False) -> list[Step]:
        """An ask's steps in order (results left out unless asked: they can be large)."""
        cols = _STEP_COLS if with_results else _STEP_COLS.replace("result,", "NULL,")
        return [_step(r) for r in self.conn.execute(f"SELECT {cols} FROM mem_steps WHERE ask=? ORDER BY seq", (ask,))]

    def set_state(self, ask: str, key: str, value: Any) -> None:
        """One value of an ask's step state (its plan, the next step, a cursor), as JSON; None removes it."""
        ask, key = _label(ask, "The ask id"), _label(key, "The state key")
        with self._write() as c:
            if value is None:
                c.execute("DELETE FROM mem_ask_state WHERE ask=? AND key=?", (ask, key))
            else:
                c.execute("INSERT INTO mem_ask_state(ask, key, value, updated) VALUES(?,?,?,?) ON CONFLICT(ask, key) "
                          "DO UPDATE SET value=excluded.value, updated=excluded.updated",
                          (ask, key, _tjson(value, "The state value", MAX_STATE_BYTES), now_iso()))

    def state(self, ask: str) -> dict:
        return {k: _tloads(v) for k, v in self.conn.execute(
            "SELECT key, value FROM mem_ask_state WHERE ask=? ORDER BY key", (ask,))}

    # -------------------------------------------------------------------------------------------- L5 calculations
    def _resolve(self, items: Sequence[Any], what: str) -> list[dict]:
        """[{name, id, hash}] for result-set names of this chat (their current content hash) and outside inputs
        given as {"name": ..., "hash": ...} (the dataset stamp, a file's hash)."""
        if isinstance(items, (str, dict)):
            items = [items]
        if len(items) > MAX_INPUTS:
            raise MemoryStoreError(f"A calculation has at most {MAX_INPUTS} {what}.")
        out = []
        for it in items:
            if isinstance(it, dict):
                name, h = it.get("name"), it.get("hash")
                if not isinstance(name, str) or not name or not isinstance(h, str) or not h:
                    raise MemoryStoreError(f"An outside {what[:-1]} is {{'name': text, 'hash': text}}.")
                out.append({"name": utf8_text(name[:MAX_LABEL], "An input name"), "id": None,
                            "hash": utf8_text(h[:200], "An input hash")})
                continue
            r = self.conn.execute("SELECT id, content_hash FROM results WHERE name=? AND state IN ('ok','truncated')",
                                  (str(it or "").lower(),)).fetchone()
            if r is None:
                raise MemoryStoreError(f"There is no result set named {str(it)[:60]!r} in this chat.")
            out.append({"name": str(it).lower(), "id": int(r[0]), "hash": r[1]})
        return out

    @staticmethod
    def _key(kind: str, code: str, params: dict, inputs: list[dict]) -> str:
        # names matter (the code refers to its inputs by name) and so does their order; ids do not (the same
        # content saved again under the same name is the same input)
        return sha("calc", kind, code, params, [[i["name"], i["hash"]] for i in inputs])

    def calc_key(self, kind: str, code: str, inputs: Sequence[Any] = (), params: dict | None = None) -> str:
        return self._key(_label(kind, "The kind"), _text(code, "The code", MAX_CODE_CHARS), params or {},
                         self._resolve(inputs, "inputs"))

    def _outputs_live(self, outputs: list[dict]) -> bool:
        for o in outputs:
            if o.get("id") is None:
                continue
            r = self.conn.execute("SELECT content_hash FROM results WHERE id=? AND name=? AND state IN "
                                  "('ok','truncated')", (o["id"], o["name"])).fetchone()
            if r is None or r[0] != o["hash"]:
                return False
        return True

    def find_calc(self, kind: str, code: str, inputs: Sequence[Any] = (), params: dict | None = None) -> Calc | None:
        """The newest successful calculation with this kind, code, params and inputs of the same content, whose
        outputs all still exist unchanged: reuse it instead of running the code again. None when there is none (or
        an input name is unknown)."""
        try:
            key = self.calc_key(kind, code, inputs, params)
        except MemoryStoreError:
            return None
        for r in self.conn.execute(f"SELECT {_CALC_COLS} FROM mem_calcs WHERE ckey=? AND status='ok' "
                                   "ORDER BY id DESC LIMIT 20", (key,)):
            calc = _calc(r)
            if self._outputs_live(calc.outputs):
                calc.reused = True
                return calc
        return None

    def log_calc(self, kind: str, code: str, inputs: Sequence[Any] = (), *, outputs: Sequence[Any] = (),
                 value: Any = None, stdout: str = "", status: str = "ok", error: str = "",
                 params: dict | None = None, ask: str = "", started: str | None = None,
                 seconds: float | None = None) -> Calc:
        """Record what was computed. inputs/outputs: result-set names of this chat (kept with their ids and content
        hashes) or outside {"name", "hash"}; value: a JSON output (a number, a small table). The same calculation
        logged again with the same outputs is not logged twice (its existing record is returned, reused=True)."""
        kind = _label(kind, "The kind")
        code = _text(code, "The code", MAX_CODE_CHARS)
        if status not in CALC_STATES:
            raise MemoryStoreError(f"A calculation's status is one of {', '.join(CALC_STATES)}.")
        params = params or {}
        params_text = _json(params, "The calculation's parameters", MAX_ARGS_CHARS)
        ins = self._resolve(inputs, "inputs")
        outs = self._resolve(outputs, "outputs")
        value_text = None if value is None else _tjson(value, "The calculation's value", MAX_VALUE_JSON)
        stdout = _text(stdout or "", "The output text", MAX_STDOUT_CHARS)
        error = _text(error or "", "The error", MAX_PREVIEW_CHARS)
        if seconds is not None and not (isinstance(seconds, (int, float)) and math.isfinite(seconds)):
            raise MemoryStoreError("seconds must be a number.")
        key = self._key(kind, code, params, ins)
        outs_text = json.dumps(outs, separators=(",", ":"))
        now = now_iso()
        with self._write() as c:
            same = c.execute(f"SELECT {_CALC_COLS} FROM mem_calcs WHERE ckey=? AND status=? AND outputs=? AND "
                             "value IS ? AND stdout=? ORDER BY id DESC LIMIT 1",
                             (key, status, outs_text, value_text, stdout)).fetchone()
            if same is not None:
                calc = _calc(same)
                calc.reused = True
                return calc
            cid = c.execute(
                "INSERT INTO mem_calcs(ckey, kind, code, params, inputs, outputs, value, stdout, status, error, ask, "
                "started, finished, seconds) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, kind, code, params_text, json.dumps(ins, separators=(",", ":")), outs_text, value_text, stdout,
                 status, error, _label(ask, "The ask id", empty=True), started or now, now,
                 None if seconds is None else float(seconds))).lastrowid
            if status == "ok":
                names = " ".join(i["name"] for i in ins + outs)
                self._fts_put("calc", cid, f"{kind} {names} {code}")
            row = c.execute(f"SELECT {_CALC_COLS} FROM mem_calcs WHERE id=?", (cid,)).fetchone()
        log.info("chat %s: calc %d logged (%s, %d inputs, %d outputs)", self.chat_id[:6], cid, kind, len(ins),
                 len(outs))
        return _calc(row)

    def calc(self, cid: int) -> Calc | None:
        r = self.conn.execute(f"SELECT {_CALC_COLS} FROM mem_calcs WHERE id=?", (int(cid),)).fetchone()
        return _calc(r) if r else None

    def calcs(self, ask: str | None = None) -> list[Calc]:
        sql = f"SELECT {_CALC_COLS} FROM mem_calcs" + (" WHERE ask=?" if ask is not None else "") + " ORDER BY id"
        return [_calc(r) for r in self.conn.execute(sql, (ask,) if ask is not None else ())]

    # -------------------------------------------------------------------------------------------- catalog and search
    def catalog(self) -> list[dict]:
        """The chat's finished result sets (id, name, title, columns, n_rows, state), newest first."""
        return [{"id": r[0], "name": r[1], "title": r[2], "columns": json.loads(r[3] or "[]"), "n_rows": r[4],
                 "state": r[5]} for r in self.conn.execute(
            "SELECT id, name, title, columns, n_rows, state FROM results WHERE state IN ('ok','truncated') "
            "ORDER BY id DESC")]

    def _sync_results(self) -> None:
        """Index result sets made since the last search (the workspace writes them; this indexes them lazily)."""
        live = {r[0]: r for r in self.conn.execute(
            "SELECT id, name, title, columns, made_by FROM results WHERE state IN ('ok','truncated')")}
        known = {r[0] for r in self.conn.execute("SELECT id FROM mem_fts_results")}
        new, gone = [i for i in live if i not in known], [i for i in known if i not in live]
        if not new and not gone:
            return
        if self._shadowed:
            # a read-only view: index into this connection's own (TEMP) search tables, which take no lock on the
            # file, so the chat's result sets are found even while it is being written
            if {"mem_chat_fts", "mem_fts_results"} <= set(self._shadowed):
                with self._lock:
                    self._index_results(self.conn, live, new, gone)
            return
        # a reader's own upkeep: never wait for the write lock (a ResultWriter may hold it for minutes); busy ->
        # MemoryBusy, and the search runs over what is indexed already
        with _transaction(self.conn, self._lock, busy_ms=0) as c:
            self._index_results(c, live, new, gone)

    def _index_results(self, c: sqlite3.Connection, live: dict, new: list, gone: list) -> None:
        """Index new result sets and drop gone ones (in c's transaction, or into TEMP tables on a read-only view)."""
        for rid in gone:
            self._fts_drop("result", rid)
            c.execute("DELETE FROM mem_fts_results WHERE id=?", (rid,))
        for rid in new:
            _, name, title, cols, made = live[rid]
            try:
                made_by = json.loads(made or "{}")
            except ValueError:
                made_by = {}
            args = made_by.get("args") if isinstance(made_by, dict) else None
            extra = json.dumps(args, ensure_ascii=False)[:2_000] if args else ""
            body = f"{name.replace('_', ' ')} {title} {' '.join(json.loads(cols or '[]'))} {extra}"
            self._fts_put("result", rid, body)
            c.execute("INSERT OR IGNORE INTO mem_fts_results(id) VALUES(?)", (rid,))

    def search(self, match: str, limit: int = 20) -> list[tuple[str, int, float, str]]:
        """(layer, id, bm25 score (lower is better), snippet) for an FTS5 expression from fts_query()."""
        try:
            self._sync_results()
        except MemoryStoreError:
            pass                            # busy: search what is indexed already
        try:
            return [(r[0], int(r[1]), float(r[2]), r[3]) for r in self.conn.execute(
                "SELECT layer, oid, bm25(mem_chat_fts), snippet(mem_chat_fts, 0, '', '', '…', 24) FROM mem_chat_fts "
                "WHERE mem_chat_fts MATCH ? ORDER BY bm25(mem_chat_fts) LIMIT ?", (match, max(1, int(limit))))]
        except sqlite3.OperationalError:
            log.info("chat %s: search failed", self.chat_id[:6])
            return []

    # -------------------------------------------------------------------------------------------- lifecycle
    def drop_ask(self, ask: str, *, busy_ms: int | None = None) -> dict:
        """An ask was deleted: its turns, steps and step state go (its calculations stay while their result sets
        do: they describe tables the chat still has). busy_ms: how long to wait for another writer (MemoryBusy
        past it)."""
        if self._shadowed and not {"mem_turns", "mem_steps", "mem_ask_state"} & main_tables(self.conn):
            return {"turns": 0, "steps": 0}                 # the file has no memory tables: nothing to remove
        self._writable(busy_ms)
        with _transaction(self.conn, self._lock, busy_ms=busy_ms) as c:
            tids = [r[0] for r in c.execute("SELECT id FROM mem_turns WHERE ask=?", (ask,))]
            for tid in tids:
                self._fts_drop("turn", tid)
            c.execute("DELETE FROM mem_turns WHERE ask=?", (ask,))
            n_steps = c.execute("DELETE FROM mem_steps WHERE ask=?", (ask,)).rowcount
            c.execute("DELETE FROM mem_ask_state WHERE ask=?", (ask,))
        return {"turns": len(tids), "steps": n_steps}


__all__ = ["ChatMemory", "Turn", "Step", "Calc", "MemoryStoreError", "MemoryFull", "MemoryBusy", "fts_query",
           "query_words",
           "text_key", "content_hash", "sha", "now_iso", "retry_locked", "ensure_schema", "schema_ready", "is_busy",
           "open_schema", "drop_shadows", "main_tables",
           "utf8_text", "mark_pending", "pending_asks", "pending_dir", "SCHEMA", "CHAT_MEMORY_VERSION"]
