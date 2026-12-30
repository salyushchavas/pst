"""The chat workspace: every table a tool makes during one chat, kept whole with its evidence, and the read-only SQL
tool over the whole dataset and those tables (no AI here).

Where it lives. A chat is a chain of asks: a follow-up typed under an answer that turned out to be a new question
is asked as a new ask whose `earlier_ask` is the one it was typed after (app.py create_ask, sessions.start_ask). The
chat's id is the id of the chain's first ask, kept in each ask.db as "chat" when the ask is made (chat_for_new); an
older ask without it finds its chat by walking the chain (chat_of). The workspace is one SQLite file per chat in the
session folder, `<session>/chats/<chat id>/workspace.db`: follow-ups share it, other chats cannot see it, and it is
removed with the session (and with the chat's last ask, remove_chat_if_unused). Asks made before this existed simply
have no workspace until a tool first needs one.

Result sets. A result set is an immutable named table with a catalog row (name, title, columns, n_rows, made_by
{tool, args, ask}, parents, created, state, note, stats, content hash). Its rows are kept in their own table with
three reserved columns:
- `_row`: 1..n, the order the tool wrote them in;
- `_src`: the row's evidence, a JSON list of source refs (below), or NULL;
- `_cells`: per-cell evidence and flags, JSON {column: {"src": [refs], "flag": ok|missing|by_name|conflict|
  unverified, "also": [other values], "also_src": [their refs], "note": text}}, or NULL.
Rows are written as they come (ResultWriter: chunks, never the whole list in memory) and read page by page. The only
row cap is MAX_RESULT_ROWS, a safety cap; reaching it sets state "truncated" with a note, never silently.

Source refs (the documented provenance convention):
- "e:<email id>" an email (any item of mail.db; the emails view's id);
- "f:<file id>"  an attached file as a whole (file id = the attachment's content hash, attachments.blob);
- "s:<file id>:<tab>:<table>:<row>" one spreadsheet row (tab = sheet position from 0, table = the sheet's table
  number, row = the sheet's own row number; the sheet_rows view's file_id, tab, table_id, row_no). A PDF's row has the same
  form: tab = its page from 0, row = the line on the page (the pdf_records view).
SQL keeps evidence when the query keeps a column named `_src` (every dataset view and result set has one; several
`_src` columns, as a join gives, are merged; src_union(_src) merges them over a GROUP BY). Without `_src`, a column
named email_id gives "e:" refs, and file_id with tab, table_id and row_no gives "s:" refs (file_id alone, "f:").

The SQL tool (run_sql). One SELECT / WITH / VALUES statement, run on a fresh connection that has, attached read-only
by our code before any check is set: mail.db as "mail", index.db as "ix" (when built) and this chat's workspace as
"ws". Then: temp views over the dataset (DATASET_VIEWS, described to the AI by schema_text) and one view per result
set, deterministic helper functions (values.py), `PRAGMA query_only`, SQLite's defensive mode, low limits (no new
attachments, bounded string length), an authorizer that allows only reads of those databases, functions and
recursive CTEs (writes, ATTACH/DETACH, PRAGMA, transactions and schema changes are denied; load_extension is off),
and a progress handler that stops the query at its time limit (a running regular expression is stopped at the same
limit by values.RegexClock, since SQLite's handler cannot reach into it). Memory is bounded by a small page cache with temp
data on disk, by SQLite's heap limit (MAX_SQLITE_HEAP), and by fetching and writing the output in batches of bounded
bytes as it streams; disk use by caps per result, per chat and per session (storage_room). The whole output is saved
as a new result set; the AI gets the result's name, size and columns, per-column summaries and the first rows, masked
by the caller's function. Per-cell evidence keeps a fingerprint of its value (value_hash), so a query carries it only
onto a column that still holds that value."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.parse
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from . import config, docrows, documents, evidence, filerows, indexdb, prompts, textutil, values
from .mask import column_token, mask_row, query_token

log = logging.getLogger("pstviewer.workspace")

CHATS_DIR = "chats"
WORKSPACE_FILE = "workspace.db"
SCHEMA_VERSION = 1

MAX_RESULT_ROWS = 20_000_000     # safety cap per result set (reported as "truncated", never silent)
MAX_RESULT_BYTES = 2 * 1024 ** 3  # and on its size (text and bytes values), so one query cannot fill the disk
MAX_COLUMNS = 400
MAX_ROW_SOURCES = 50_000         # refs kept per row (or cell); more are counted in stats["sources_cut"]
MAX_NAME = 48
CHUNK_ROWS = 2_000               # rows per INSERT batch (and the most per fetch from a query)
COMMIT_ROWS = 50_000             # rows per transaction while a result set is written
FLUSH_BYTES = 16 * 1024 ** 2     # and bytes: a batch of wide rows is written before it holds more than this
COMMIT_BYTES = 64 * 1024 ** 2      # a commit cannot be stopped half way: with 256 MB a slow disk ended a query 6 s after its time limit
FETCH_BYTES = 32 * 1024 ** 2     # a query's rows are fetched in batches of about this size (fewer rows when wide)
HASH_BY_REPR = 65_536            # rows up to this size are hashed whole by repr(); wider ones value by value
MAX_CHAT_BYTES = 8 * 1024 ** 3   # storage budget of one chat's saved results (approximate data size)
MAX_SESSION_CHAT_BYTES = 32 * 1024 ** 3   # and of all chats of one session together
DISTINCT_CAP = 10_000            # distinct values counted per column; past it the count reads "10,000+"
DISTINCT_BUDGET = 200_000        # distinct values counted per result over all its columns (bounds memory when wide)
DISTINCT_MIN = 500               # but at least this many per column

SQL_SECONDS = 30.0               # default time limit of one query (including saving its output)
MAX_SQL_SECONDS = 600.0
MAX_SQL_CHARS = 20_000
MAX_VALUE_BYTES = 32 * 1024 * 1024   # longest string or blob a query may make (SQLITE_LIMIT_LENGTH)
# SQLite's hard heap limit is one budget for the WHOLE process (every connection: other users' queries, index
# builds, memory stores), not one per query. So it is set once, sized for SQL_SLOTS queries at a time with
# QUERY_HEAP each plus room for everything else, and run_sql lets at most SQL_SLOTS queries run at once (a query
# waits for a slot within its own time limit). One heavy query can then not take the room every other query of
# the server needs. (A query is not held to QUERY_HEAP by SQLite itself; the length, column, cache and temp-file
# limits keep ordinary ones far below it.)
SQL_SLOTS = max(1, int(os.environ.get("PSTV_SQL_SLOTS", "4") or 4))
QUERY_HEAP = 512 * 1024 ** 2         # what one query is planned to need at most (one wide row of many 32 MB values
                                     # would otherwise be built whole in memory before any check could run)
MAX_SQLITE_HEAP = SQL_SLOTS * QUERY_HEAP + 512 * 1024 ** 2
BUSY_MS = 30_000                     # how long a workspace write waits for another writer (less under run_sql)
QUERY_CACHE_KIB = 8 * 1024           # page cache per attached database of a query connection (bounds sorting
                                     # and grouping memory; the rest spills to temporary files)
PROGRESS_OPS = 10_000                # VM steps between time checks
PREVIEW_ROWS = 15
PREVIEW_CELL = 160

FLAGS = ("ok", "missing", "by_name", "conflict", "unverified")
_CHAT_ID = re.compile(r"[A-Za-z0-9_-]{6,40}")
_HEX = r"[0-9a-f]{64}"
REF_RE = re.compile(rf"e:\d{{1,19}}|f:{_HEX}|s:{_HEX}:-?\d{{1,6}}:\d{{1,6}}:\d{{1,9}}")
_REF_FULL = re.compile(rf"(?:{REF_RE.pattern})\Z")
_REF_FIND = re.compile(rf"(?<![\w:])(?:{REF_RE.pattern})(?![\w:])")      # refs inside other text
_NAME_RE = re.compile(r"[a-z][a-z0-9_]*\Z")
RESERVED_COLUMNS = ("_row", "_src", "_cells")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS results(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL DEFAULT '',
  columns TEXT NOT NULL,
  n_rows INTEGER NOT NULL DEFAULT 0,
  made_by TEXT NOT NULL DEFAULT '{}',
  parents TEXT NOT NULL DEFAULT '[]',
  created TEXT NOT NULL,
  state TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  stats TEXT NOT NULL DEFAULT '{}',
  content_hash TEXT NOT NULL DEFAULT '',
  pid INTEGER,
  tbl TEXT NOT NULL);
"""
# results.state: writing (being written; never shown) | ok | truncated (stopped at the safety cap: note says so)

# Names a result set cannot take: the dataset views and words SQL reads as its own.
_SQL_WORDS = frozenset("""abort action add after all alter always analyze and as asc attach autoincrement before begin
between by cascade case cast check collate column commit conflict constraint create cross current current_date
current_time current_timestamp database default deferrable deferred delete desc detach distinct do drop each else end
escape except exclude exclusive exists explain fail filter first following for foreign from full generated glob group
groups having if ignore immediate in index indexed initially inner insert instead intersect into is isnull join key
last left like limit match materialized natural no not nothing notnull null nulls of offset on or order others outer
over partition plan pragma preceding primary query raise range recursive references regexp reindex release rename
replace restrict returning right rollback row rows savepoint select set table temp temporary then ties to transaction
trigger unbounded union unique update using vacuum values view virtual when where window with without""".split())
# and the table names a query reads without a schema: SQLite's table-valued functions (a result's temp view named
# json_each would hide the function the sheet_cells view is built on, for the rest of the chat) and the raw tables
_TABLE_FUNCTIONS = frozenset(("json_each", "json_tree", "jsonb_each", "jsonb_tree", "generate_series", "dbstat",
                              "carray", "completion", "series", "fts3", "fts4", "fts5", "rtree", "geopoly"))
_RESERVED_PREFIXES = ("sqlite", "pragma_", "json", "fts", "rs_")


def _raw_tables() -> frozenset[str]:
    """The tables of mail.db and index.db by name (read from their schemas, so a new table is covered)."""
    from . import store
    found = re.findall(r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)",
                       store.SCHEMA + indexdb.SCHEMA, re.I)
    return frozenset(n.lower() for n in found) | {"meta", "results"}


def reserved_name(name: str) -> bool:
    """A name a result set cannot take (it would hide something a query needs)."""
    return (name in _SQL_WORDS or name in DATASET_VIEWS or name in _FUNCTION_NAMES or name in _TABLE_FUNCTIONS
            or name in _RAW_TABLE_NAMES or name.startswith(_RESERVED_PREFIXES))


class WorkspaceError(Exception):
    """A request the workspace refuses (a bad name, an unknown result set); the message can be told to the AI."""


# ------------------------------------------------------------------------------------------------ chats
def valid_chat_id(chat_id: str | None) -> bool:
    return isinstance(chat_id, str) and _CHAT_ID.fullmatch(chat_id) is not None


def chat_dir(session_dir: Path, chat_id: str) -> Path:
    if not valid_chat_id(chat_id):
        raise WorkspaceError("Not a chat id.")
    return Path(session_dir) / CHATS_DIR / chat_id


def _ask_meta(ask_dir: Path, keys: tuple[str, ...]) -> dict | None:
    """Values of these meta keys in an ask.db, read-only (never upgrading or creating it); None without one."""
    path = Path(ask_dir) / "ask.db"
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(indexdb.ro_uri(path), uri=True, timeout=5)
        try:
            rows = conn.execute(f"SELECT key, value FROM meta WHERE key IN ({','.join('?' * len(keys))})",
                                keys).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    out: dict = {}
    for key, raw in rows:
        try:
            out[key] = json.loads(raw) if raw is not None else None
        except ValueError:
            out[key] = None
    return out


MAX_CHAIN = 500


def chat_of(ask_dir: Path) -> str | None:
    """The chat an ask belongs to: its stored "chat", else the first ask of its earlier_ask chain (asks made
    before chats were kept), even when that ask has since been deleted. None when the ask has no ask.db."""
    ask_dir = Path(ask_dir)
    meta = _ask_meta(ask_dir, ("chat", "earlier_ask"))
    if meta is None:
        return None
    if valid_chat_id(meta.get("chat")):
        return meta["chat"]
    root, seen = ask_dir.name, {ask_dir.name}
    earlier = meta.get("earlier_ask")
    while valid_chat_id(earlier) and earlier not in seen and len(seen) < MAX_CHAIN:
        seen.add(earlier)
        root = earlier
        other = _ask_meta(ask_dir.parent / earlier, ("chat", "earlier_ask"))
        if other is None:
            # that ask was deleted: it was still the chain's first ask, so the chat keeps its id (as a stored
            # "chat" does); else deleting it would move the chat and drop the workspace its follow-ups use
            break
        if valid_chat_id(other.get("chat")):
            return other["chat"]
        earlier = other.get("earlier_ask")
    return root


def chat_for_new(asks_dir: Path, aid: str, earlier: str | None) -> str:
    """The chat a new ask joins: the chat of the ask it was typed after, or a new chat named after itself."""
    if valid_chat_id(earlier):
        found = chat_of(Path(asks_dir) / earlier)
        if valid_chat_id(found):
            return found
    return aid


def remove_chat_if_unused(session_dir: Path, chat_id: str | None) -> bool:
    """Remove a chat's workspace once no ask of the session belongs to it (its last ask was deleted)."""
    if not valid_chat_id(chat_id):
        return False
    folder = Path(session_dir) / CHATS_DIR / chat_id
    if not folder.exists():
        return False
    asks = Path(session_dir) / "asks"
    for ask_dir in (asks.iterdir() if asks.is_dir() else ()):
        if ask_dir.is_dir() and chat_of(ask_dir) == chat_id:
            return False
    shutil.rmtree(folder, ignore_errors=True)
    log.info("chat %s workspace removed", chat_id[:6])
    return True


# ------------------------------------------------------------------------------------------------ provenance
def parse_src(value: Any) -> tuple[list[str], int]:
    """(refs, n_bad) of a provenance value as SQL or a tool gives it: an email id (int or digits), a ref, a JSON list
    of either (nested lists flattened), or text holding refs (as group_concat makes). Each ref once, in order."""
    out: list[str] = []
    bad = 0

    def add(ref: str) -> None:
        out.append(ref)

    def walk(v: Any, depth: int = 0) -> None:
        nonlocal bad
        if v is None or v == "":
            return
        if isinstance(v, bool):
            bad += 1
        elif isinstance(v, int):
            if 0 <= v < 2 ** 63:
                add(f"e:{v}")
            else:
                bad += 1
        elif isinstance(v, float):
            if v.is_integer() and 0 <= v < 2 ** 53:
                add(f"e:{int(v)}")
            else:
                bad += 1
        elif isinstance(v, (list, tuple)):
            if depth > 20:
                bad += 1
                return
            for x in v:
                walk(x, depth + 1)
        elif isinstance(v, str):
            s = v.strip()
            if s.isdigit() and len(s) <= 19:
                add(f"e:{int(s)}")
            elif _REF_FULL.match(s):
                add(s)
            elif s.startswith("[") and depth <= 20:
                try:
                    walk(json.loads(s), depth + 1)
                    return
                except (ValueError, RecursionError):
                    pass
                _text_refs(s)
            else:
                _text_refs(s)
        else:
            bad += 1

    def _text_refs(s: str) -> None:
        nonlocal bad
        found = _REF_FIND.findall(s)
        if found:
            out.extend(found)
            return
        parts = [p for p in re.split(r"[\s,;]+", s) if p]
        if parts and all(p.isdigit() and len(p) <= 19 for p in parts):
            out.extend(f"e:{int(p)}" for p in parts)
        else:
            bad += 1

    walk(value)
    return list(dict.fromkeys(out)), bad


def email_ids(refs: Iterable[str]) -> list[int]:
    """The email ids named directly by refs ("e:" only; see source_emails for files and sheet rows)."""
    return [int(r[2:]) for r in refs if r.startswith("e:")]


def source_emails(conn: sqlite3.Connection, refs: Iterable[str]) -> list[int]:
    """Every email a set of refs points to, newest first: "e:" refs themselves, and for "f:"/"s:" refs every email
    that carries the file (mail.attachments.blob). conn: mail.db (indexdb.open_mail)."""
    ids = set(email_ids(refs))
    blobs = sorted({r.split(":")[1] for r in refs if r[:2] in ("f:", "s:")})
    for i in range(0, len(blobs), 500):
        part = blobs[i:i + 500]
        ids.update(r[0] for r in conn.execute(
            f"SELECT DISTINCT item_id FROM attachments WHERE blob IN ({','.join('?' * len(part))})", part))
    if not ids:
        return []
    order: list[tuple[str, int]] = []
    id_list = sorted(ids)
    for i in range(0, len(id_list), 500):
        part = id_list[i:i + 500]
        order += [(r[1] or "", r[0]) for r in conn.execute(
            f"SELECT id, date FROM items WHERE id IN ({','.join('?' * len(part))})", part)]
    order.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [i for _, i in order]


def value_hash(v: Any) -> str:
    """A short fingerprint of one stored value, kept in its cell's evidence ("h"). A query that selects _cells
    carries an entry only onto an output column holding the very value the entry was written for, so evidence
    never lands on a value it is not about (swapped names, coalesce() from another table, a literal named like the
    source column). Empty (NULL or '') is one value; 10 and 10.0 are one value, as in SQL."""
    if v is None or v == "":
        key = b"n"
    elif type(v) is str:
        key = b"s" + v.encode("utf-8", "surrogatepass")
    elif type(v) is bytes:
        key = b"b" + v
    elif type(v) is float and v.is_integer() and abs(v) < 2 ** 63:
        key = b"i%d" % int(v)
    elif type(v) is int:
        key = b"i%d" % v
    elif type(v) is float:
        key = b"f" + repr(v).encode()
    else:
        key = b"s" + str(v).encode("utf-8", "surrogatepass")
    return hashlib.blake2b(key, digest_size=6).hexdigest()


def _clean_cells(cells: Any, columns: Sequence[str], counts: dict, vals: Sequence | None = None) -> str | None:
    """A row's per-cell evidence as stored: only known columns, refs parsed, flags checked, and each entry with the
    fingerprint of the value it is for (value_hash; any "h" given is replaced by the stored value's own)."""
    if cells is None or cells == "":
        return None
    if isinstance(cells, str):
        try:
            cells = json.loads(cells)
        except ValueError:
            counts["bad_cells"] += 1
            return None
    if not isinstance(cells, dict):
        counts["bad_cells"] += 1
        return None
    where = {c: i for i, c in enumerate(columns)}
    out: dict = {}
    for col, info in cells.items():
        if col not in where:
            _count_dropped(counts, col, info)
            continue
        if not isinstance(info, dict):
            counts["bad_cells"] += 1
            continue
        entry: dict = {}
        if info.get("src") not in (None, "", []):
            refs, bad = parse_src(info.get("src"))
            counts["bad_src"] += bad
            if len(refs) > MAX_ROW_SOURCES:
                counts["sources_cut"] += len(refs) - MAX_ROW_SOURCES
                refs = refs[:MAX_ROW_SOURCES]
            if refs:
                entry["src"] = refs
        flag = info.get("flag")
        if flag is not None:
            if flag in FLAGS:
                entry["flag"] = flag
                counts["flags"][flag] = counts["flags"].get(flag, 0) + 1
            else:
                counts["bad_cells"] += 1
        also = info.get("also")
        if isinstance(also, list) and also:
            entry["also"] = [x if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)[:2000]
                             for x in also[:50]]
            if info.get("also_src") not in (None, "", []):
                arefs, bad = parse_src(info.get("also_src"))
                counts["bad_src"] += bad
                if arefs:
                    entry["also_src"] = arefs[:MAX_ROW_SOURCES]
        note = info.get("note").strip() if isinstance(info.get("note"), str) else ""
        if note:
            entry["note"] = note[:500]
        kind = info.get("kind")             # what kind of value the cell holds ("hourly rate", "invoice date")
        if isinstance(kind, str) and kind.strip():
            entry["kind"] = " ".join(kind.split())[:60]
        if info.get("other_event") is True:  # its value is from an older row that disagrees with the newest one
            entry["other_event"] = True
        if isinstance(also, list) and len(also) > 50 or len(note) > 500:
            counts["cells_shortened"] = counts.get("cells_shortened", 0) + 1     # said, never silent
        if entry:
            if vals is not None:
                entry["h"] = value_hash(vals[where[col]])
            out[col] = entry
            counts["cells"] = counts.get("cells", 0) + 1
    return json.dumps(out, ensure_ascii=False, separators=(",", ":")) if out else None


# ------------------------------------------------------------------------------------------------ catalog
@dataclass
class ResultInfo:
    id: int
    name: str
    title: str
    columns: list[str]
    n_rows: int
    made_by: dict
    parents: list[str]
    created: str
    state: str
    note: str
    stats: dict
    content_hash: str
    table: str

    @property
    def truncated(self) -> bool:
        return self.state == "truncated"

    def as_dict(self) -> dict:
        return {"name": self.name, "title": self.title, "columns": list(self.columns), "n_rows": self.n_rows,
                "made_by": dict(self.made_by), "parents": list(self.parents), "created": self.created,
                "state": self.state, "note": self.note, "stats": dict(self.stats), "content_hash": self.content_hash}


@dataclass
class Row:
    n: int                      # _row, from 1
    values: list
    src: list[str]
    cells: dict


@dataclass
class Page:
    name: str
    columns: list[str]
    total: int
    offset: int
    rows: list[Row]


MAX_MADE_BY = 100_000            # characters of a result's made_by (a query is at most MAX_SQL_CHARS: always whole)
MAX_ARG_TEXT = 20_000            # characters kept of one long text argument when made_by is too long


def _made_by_text(made: dict) -> str:
    """made_by as stored: valid JSON whatever its size. When too long, each long text argument is cut (marked with
    "_truncated" and its full length), never the JSON itself, and "tool" and "ask" are always kept."""
    text = json.dumps(made, ensure_ascii=False, default=str)
    if len(text) <= MAX_MADE_BY:
        return text
    args = made.get("args")
    cut: dict = {"_truncated": True, "_chars": len(text)}
    if isinstance(args, dict):
        for k, v in list(args.items())[:200]:
            v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
            cut[str(k)[:200]] = v if len(v) <= MAX_ARG_TEXT else v[:MAX_ARG_TEXT] + "…"
    else:
        cut["text"] = json.dumps(args, ensure_ascii=False, default=str)[:MAX_ARG_TEXT]
    short = {k: (str(v)[:500] if not isinstance(v, (int, float)) else v) for k, v in made.items() if k != "args"}
    short["args"] = cut
    text = json.dumps(short, ensure_ascii=False, default=str)
    if len(text) > MAX_MADE_BY:              # very many long arguments: keep only the lineage keys
        text = json.dumps({"tool": str(made.get("tool", ""))[:200], "ask": str(made.get("ask", ""))[:200],
                           "args": {"_truncated": True, "_chars": cut["_chars"]}}, ensure_ascii=False)
    return text


def _info(r: sqlite3.Row | tuple) -> ResultInfo:
    def j(v, default):
        try:
            got = json.loads(v) if v else default
        except ValueError:
            got = default
        return got if isinstance(got, type(default)) else default
    return ResultInfo(id=int(r[0]), name=r[1], title=r[2] or "", columns=j(r[3], []), n_rows=int(r[4] or 0),
                      made_by=j(r[5], {}), parents=j(r[6], []), created=r[7] or "", state=r[8], note=r[9] or "",
                      stats=j(r[10], {}), content_hash=r[11] or "", table=r[12])


_INFO_COLS = "id, name, title, columns, n_rows, made_by, parents, created, state, note, stats, content_hash, tbl"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _qi(name: str) -> str:
    """A quoted SQL identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":                # os.kill(pid, 0) is Ctrl+C there, and says nothing of a program that is gone
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.GetExitCodeProcess.argtypes, k.CloseHandle.argtypes = (wintypes.HANDLE, wintypes.LPDWORD), (wintypes.HANDLE,)
        handle = k.OpenProcess(0x1000, False, int(pid))         # to ask about it, nothing more
        if not handle:
            return ctypes.get_last_error() == 5                 # another user's
        code = wintypes.DWORD()
        asked = k.GetExitCodeProcess(handle, ctypes.byref(code))
        k.CloseHandle(handle)
        return not asked or code.value == 259                   # still running
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


class Workspace:
    """One chat's workspace.db (read and write). Open with Workspace.open(session_dir, chat_id)."""

    def __init__(self, session_dir: Path, chat_id: str, *, create: bool = True):
        self.session_dir = Path(session_dir)
        self.chat_id = chat_id
        self.dir = chat_dir(self.session_dir, chat_id)
        self.path = self.dir / WORKSPACE_FILE
        if not create and not self.path.exists():
            raise FileNotFoundError("This chat has no workspace yet.")
        if create:
            (self.session_dir / CHATS_DIR).mkdir(mode=0o700, exist_ok=True)
            self.dir.mkdir(mode=0o700, exist_ok=True)
        uri = "file:" + urllib.parse.quote(str(self.path.resolve())) + ("?mode=rwc" if create else "?mode=rw")
        self.conn = sqlite3.connect(uri, uri=True, timeout=BUSY_MS / 1000, isolation_level=None,
                                    check_same_thread=False)
        self.conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")
        self._lock = threading.RLock()
        try:
            if self.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
            self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('version', ?)", (str(SCHEMA_VERSION),))
            self._drop_abandoned()
        except Exception:
            self.conn.close()
            raise

    @classmethod
    def open(cls, session_dir: Path, chat_id: str, *, create: bool = True) -> "Workspace | None":
        """The chat's workspace; None when create is False and it has none yet."""
        try:
            return cls(session_dir, chat_id, create=create)
        except FileNotFoundError:
            return None

    @classmethod
    def for_ask(cls, ask_dir: Path, *, create: bool = True) -> "Workspace | None":
        """The workspace of the chat an ask belongs to (ask_dir = <session>/asks/<aid>)."""
        ask_dir = Path(ask_dir)
        cid = chat_of(ask_dir)
        if not valid_chat_id(cid):
            return None
        return cls.open(ask_dir.parent.parent, cid, create=create)

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Workspace":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _drop_abandoned(self) -> None:
        """A result set left "writing" by a process that is gone (a crash, a kill) never becomes visible: its rows
        are dropped so a retry starts clean under the same name."""
        stale = [(i, tbl) for i, tbl, pid in self.conn.execute(
            "SELECT id, tbl, pid FROM results WHERE state='writing'") if not _pid_alive(pid)]
        for rid, tbl in stale:
            self.conn.execute(f"DROP TABLE IF EXISTS {_qi(tbl)}")
            self.conn.execute("DELETE FROM results WHERE id=?", (rid,))
        if stale:
            log.info("workspace %s: %d abandoned result sets dropped", self.chat_id[:6], len(stale))

    # -------------------------------------------------------------------------------------------- catalog
    def catalog(self) -> list[ResultInfo]:
        """Every finished result set, oldest first."""
        return [_info(r) for r in self.conn.execute(
            f"SELECT {_INFO_COLS} FROM results WHERE state IN ('ok','truncated') ORDER BY id")]

    def mark(self, name: str, **facts) -> None:
        """Adds facts to what a saved result knows of itself (its stats)."""
        info = self.info(name)
        if info is not None:
            with self.conn:
                self.conn.execute("UPDATE results SET stats=? WHERE id=?", (json.dumps({**(info.stats or {}), **facts}, default=str), info.id))

    def unfinished(self, name: str, depth: int = 6) -> str:
        """The line of a list whose reading ended early, also for a result made from it; "" for whole ones."""
        info = self.info(name)
        if info is None or depth <= 0:
            return ""
        own = (info.stats or {}).get("unfinished")
        return str(own) if own else next((x for p in info.parents if (x := self.unfinished(p, depth - 1))), "")

    def info(self, name: str) -> ResultInfo | None:
        r = self.conn.execute(f"SELECT {_INFO_COLS} FROM results WHERE name=? AND state IN ('ok','truncated')",
                              (str(name or "").lower(),)).fetchone()
        return _info(r) if r else None

    def _need(self, name: str) -> ResultInfo:
        info = self.info(name)
        if info is None:
            raise WorkspaceError(f"There is no result set named {str(name)[:60]!r} in this chat.")
        return info

    def unique_name(self, base: str) -> str:
        """A free result-set name from `base`: lowercased, letters, digits and _ only, never a reserved name
        (a dataset view, a helper, an SQL word, a table-valued function, a raw table: reserved_name) -> "r_name";
        "name_2", "name_3"... when it is taken."""
        name = re.sub(r"[^a-z0-9_]+", "_", textutil.norm(str(base or "")).replace(" ", "_")).strip("_")
        if not name or not name[0].isalpha():
            name = "r_" + name if name else "result"
        name = name[:MAX_NAME].rstrip("_") or "result"
        if reserved_name(name):
            name = "r_" + name
        taken = {r[0] for r in self.conn.execute("SELECT name FROM results")}
        if name not in taken:
            return name
        n = 2
        while f"{name[:MAX_NAME - 6]}_{n}" in taken:
            n += 1
        return f"{name[:MAX_NAME - 6]}_{n}"

    def create(self, name: str, columns: Sequence[str], *, title: str = "", made_by: dict | None = None,
               parents: Sequence[str] = (), ask: str = "", max_rows: int = MAX_RESULT_ROWS,
               max_bytes: int = MAX_RESULT_BYTES) -> "ResultWriter":
        """A new result set, written through the returned ResultWriter (use it as a context manager: an error inside
        drops the set). `name` is made unique (see unique_name); the writer's .name is the one used."""
        cols = unique_columns(columns)
        if not cols:
            raise WorkspaceError("A result set needs at least one column.")
        if len(cols) > MAX_COLUMNS:
            raise WorkspaceError(f"A result set can have at most {MAX_COLUMNS} columns.")
        made = dict(made_by or {})
        if ask:
            made.setdefault("ask", ask)
        room, budget = self.storage_room()
        if room <= 0:
            raise WorkspaceError(_BUDGET_FULL[budget])
        with self._lock:
            if self.conn.in_transaction:
                # a ResultWriter holds this connection's write transaction until it is closed: one at a time
                raise WorkspaceError("Another result set of this chat is being written; finish it first.")
            self.conn.execute("BEGIN IMMEDIATE")      # the name is chosen inside the write lock: no two take it
            try:
                final = self.unique_name(name)
                cur = self.conn.execute(
                    "INSERT INTO results(name, title, columns, made_by, parents, created, state, pid, tbl) "
                    "VALUES(?,?,?,?,?,?,'writing',?,'')",
                    (final, str(title or "")[:300], json.dumps(cols, ensure_ascii=False),
                     _made_by_text(made),
                     json.dumps([str(p) for p in parents][:200]), _now_iso(), os.getpid()))
                rid = int(cur.lastrowid)
                tbl = f"rs_{rid}"
                body = ", ".join(_qi(c) for c in cols)
                self.conn.execute(f"CREATE TABLE {_qi(tbl)}(_row INTEGER PRIMARY KEY, {body}, _src TEXT, _cells TEXT)")
                self.conn.execute("UPDATE results SET tbl=? WHERE id=?", (tbl, rid))
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
        try:
            cap, which = (room, budget) if room < max_bytes else (max_bytes, "result")
            return ResultWriter(self, rid, final, tbl, cols, max_rows, cap, which)
        except sqlite3.OperationalError:
            # the write lock could not be had (another process held it past the busy timeout): undo the reservation
            try:
                self.conn.execute(f"DROP TABLE IF EXISTS {_qi(tbl)}")
                self.conn.execute("DELETE FROM results WHERE id=?", (rid,))
            except sqlite3.Error:
                pass                        # left "writing": dropped by the next open once this process is gone
            raise

    def storage_room(self) -> tuple[int, str]:
        """(bytes a new result may still take, which budget sets it: "chat" | "session" | "disk"). Results are
        bounded one by one (MAX_RESULT_BYTES), and their sum too, so many results cannot fill a disk that other
        sessions share: this chat's files (MAX_CHAT_BYTES), all chats of the session (MAX_SESSION_CHAT_BYTES)
        and the disk's free space less the app's reserve (config.DISK_RESERVE_GB)."""
        chat = _tree_bytes(self.dir)
        chats = _tree_bytes(self.session_dir / CHATS_DIR)
        try:
            free = shutil.disk_usage(self.dir).free - int(config.DISK_RESERVE_GB * config.GB)
        except OSError:
            free = MAX_CHAT_BYTES
        return min((MAX_CHAT_BYTES - chat, "chat"), (MAX_SESSION_CHAT_BYTES - chats, "session"), (free, "disk"),
                   key=lambda x: x[0])

    def rows(self, name: str, offset: int = 0, limit: int = 100) -> Page:
        """One page of a result set, in its order (offset from 0)."""
        info = self._need(name)
        offset, limit = max(0, int(offset)), max(0, min(int(limit), 10_000))
        cols = ", ".join(_qi(c) for c in info.columns)
        rows = [self._row(r, len(info.columns)) for r in self.conn.execute(
            f"SELECT _row, {cols}, _src, _cells FROM {_qi(info.table)} WHERE _row > ? ORDER BY _row LIMIT ?",
            (offset, limit))]
        return Page(name=info.name, columns=list(info.columns), total=info.n_rows, offset=offset, rows=rows)

    def iter_rows(self, name: str, batch: int = CHUNK_ROWS) -> Iterator[Row]:
        """Every row of a result set, in order, read in batches (a fresh pass each call; the set never changes)."""
        info = self._need(name)
        cols = ", ".join(_qi(c) for c in info.columns)
        last = 0
        while True:
            got = self.conn.execute(f"SELECT _row, {cols}, _src, _cells FROM {_qi(info.table)} WHERE _row > ? "
                                    f"ORDER BY _row LIMIT ?", (last, batch)).fetchall()
            if not got:
                return
            for r in got:
                yield self._row(r, len(info.columns))
            last = got[-1][0]

    @staticmethod
    def _row(r: tuple, n: int) -> Row:
        src = []
        if r[n + 1]:
            try:
                src = json.loads(r[n + 1])
            except ValueError:
                src = []
        cells = {}
        if r[n + 2]:
            try:
                cells = json.loads(r[n + 2])
            except ValueError:
                cells = {}
        if isinstance(cells, dict):
            # the value fingerprint is the workspace's own check (value_hash), not evidence: readers never see it
            cells = {k: ({x: y for x, y in e.items() if x != "h"} if isinstance(e, dict) else e)
                     for k, e in cells.items()}
        return Row(n=int(r[0]), values=list(r[1:n + 1]), src=src if isinstance(src, list) else [],
                   cells=cells if isinstance(cells, dict) else {})

    def source(self, name: str, describe: Callable[[list[str]], str] | None = None) -> "ResultSource":
        """The result set as a table source for make_file (columns, title, rows(), rows_with_source())."""
        return ResultSource(self, self._need(name), describe)

    def schema_text(self) -> str:
        """The SQL tool's description for the AI, naming only the views this session's index allows."""
        conn, views = open_query_connection(self, _Guard(time.monotonic() + 30, None))
        conn.close()
        return schema_text(views)

    def catalog_text(self, max_chars: int = 3_000) -> str:
        """The chat's result sets for the AI, newest first, one line each: name, size, title, columns, how made.
        Bounded; the line count left out is said."""
        infos = list(reversed(self.catalog()))
        if not infos:
            return "No saved results in this chat yet."
        lines: list[str] = []
        used = 0
        for k, info in enumerate(infos):
            made = info.made_by.get("tool") or "tool"
            cols = ", ".join(info.columns[:30]) + (f", … ({len(info.columns)} columns)" if len(info.columns) > 30 else "")
            extra = " (cut at the safety cap)" if info.truncated else ""
            from_ = f"; from {', '.join(info.parents[:5])}" if info.parents else ""
            title = f" — {info.title}" if info.title and info.title != info.name else ""
            line = f"- {info.name}{title}: {info.n_rows:,} rows{extra}; columns: {cols}; made by {made}{from_}"
            if used + len(line) + 1 > max_chars and lines:
                lines.append(f"- … {len(infos) - k:,} older results not listed")
                break
            lines.append(line[:max_chars])
            used += len(line) + 1
        return "Saved results in this chat (query them by name in sql):\n" + "\n".join(lines)


def _tree_bytes(folder: Path) -> int:
    """Bytes of the files under a folder (a chat's workspace and WAL, its tool folders)."""
    total, stack = 0, [str(folder)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


_BUDGET_FULL = {
    "chat": f"This chat's saved results have reached its storage budget ({MAX_CHAT_BYTES // 1024 ** 3} GB); "
            "nothing more can be saved in it. Start a new chat, or save smaller results.",
    "session": f"The saved results of all chats of this upload have reached their storage budget "
               f"({MAX_SESSION_CHAT_BYTES // 1024 ** 3} GB); nothing more can be saved.",
    "disk": "The disk is nearly full, so no result can be saved right now.",
}


def unique_columns(columns: Sequence[str]) -> list[str]:
    """Column names as stored: trimmed, blank -> "column_N", reserved names (_row, _src, _cells) and repeats
    (compared without case, as SQLite does) -> "name_2", "name_3"..."""
    out: list[str] = []
    seen: set[str] = set(RESERVED_COLUMNS)
    for i, raw in enumerate(columns, 1):
        name = " ".join(str(raw if raw is not None else "").split())[:120] or f"column_{i}"
        base, n = name, 2
        while name.lower() in seen:
            name = f"{base}_{n}"
            n += 1
        seen.add(name.lower())
        out.append(name)
    return out


_NUMBER_START = frozenset("0123456789$€£¥₹(+-−. ")


def distinct_cap(n_columns: int) -> int:
    """Distinct values counted per column of a result this wide: DISTINCT_BUDGET shared by its columns."""
    return max(DISTINCT_MIN, min(DISTINCT_CAP, DISTINCT_BUDGET // max(1, n_columns)))


class _ColumnStats:
    """Per-column summary built while rows are written. Memory is bounded: distinct values are counted up to `cap`
    per column (distinct_cap: a wide result counts fewer per column). Numbers are kept as themselves (1 and 1.0 are
    one value, as in SQL; -1 and -2 two, which their hashes are not), text and bytes by their hash."""

    __slots__ = ("filled", "distinct", "hashes", "cap", "capped", "n_num", "num_min", "num_max", "int_sum", "float_sum",
                 "float_comp", "n_date", "date_min", "date_max", "num_text")

    _ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?\Z")

    def __init__(self, cap: int = DISTINCT_CAP) -> None:
        self.filled = 0
        self.distinct: set = set()      # numbers, as themselves
        self.hashes: set = set()        # text and bytes, by hash (a set of ints: small)
        self.cap = cap
        self.capped = False
        self.n_num = 0
        self.num_min = self.num_max = None
        self.int_sum = 0
        self.float_sum = 0.0
        self.float_comp = 0.0           # Neumaier compensation: the float sum stays exact to the last digit
        self.n_date = 0
        self.date_min = self.date_max = None
        self.num_text = 0

    def add(self, v: Any) -> None:
        # Called once per cell of every row written (millions of times): type checks by identity, cheap pre-checks
        # before any regular expression, and a hash in place of the value for the distinct count.
        if v is None:
            return
        t = type(v)
        if t is str and not v:
            return
        if t is float and v != v:
            return                      # NaN: not a value
        self.filled += 1
        if not self.capped:
            if t is int or t is float:
                self.distinct.add(v)
            else:
                self.hashes.add(hash(v))
            if len(self.distinct) + len(self.hashes) > self.cap:
                self.capped = True
                self.distinct, self.hashes = set(), set()
        if t is int:
            self.n_num += 1
            if self.num_min is None or v < self.num_min:
                self.num_min = v
            if self.num_max is None or v > self.num_max:
                self.num_max = v
            self.int_sum += v
        elif t is float:
            self.n_num += 1
            if self.num_min is None or v < self.num_min:
                self.num_min = v
            if self.num_max is None or v > self.num_max:
                self.num_max = v
            total = self.float_sum + v
            if abs(self.float_sum) >= abs(v):
                self.float_comp += (self.float_sum - total) + v
            else:
                self.float_comp += (v - total) + self.float_sum
            self.float_sum = total
        elif t is str:
            n = len(v)
            if 10 <= n <= 32 and v[4] == "-" and v[:4].isdigit() and self._ISO_DAY.match(v):
                self.n_date += 1
                if self.date_min is None or v < self.date_min:
                    self.date_min = v
                if self.date_max is None or v > self.date_max:
                    self.date_max = v
            elif n <= 40 and v[0] in _NUMBER_START and values.to_number(v) is not None:
                self.num_text += 1

    def as_dict(self) -> dict:
        out: dict = {"filled": self.filled,
                     "distinct": f"{self.cap:,}+" if self.capped else len(self.distinct) + len(self.hashes)}
        if self.n_num:
            floats = self.float_sum + self.float_comp
            total = self.int_sum + floats if floats else self.int_sum
            out["numbers"] = {"n": self.n_num, "min": self.num_min, "max": self.num_max,
                              "sum": round(total, 6) if isinstance(total, float) else total}
        if self.n_date:
            out["dates"] = {"n": self.n_date, "min": self.date_min, "max": self.date_max}
        if self.num_text:
            out["numbers_as_text"] = self.num_text
        return out


class ResultWriter:
    """Writes one result set row by row (Workspace.create). Rows go to disk in chunks; close() makes the set
    visible, abort() (or an exception inside `with`) drops it."""

    def __init__(self, ws: Workspace, rid: int, name: str, table: str, columns: list[str], max_rows: int,
                 max_bytes: int = MAX_RESULT_BYTES, budget: str = "result"):
        self.ws, self.id, self.name, self.table, self.columns = ws, rid, name, table, columns
        self.max_rows = max(1, int(max_rows))
        self.max_bytes = max(1, int(max_bytes))
        self.budget = budget                # which cap max_bytes is: "result" | "chat" | "session" | "disk"
        self.size = 0                       # approximate bytes written (text/bytes lengths, 8 a number)
        self._width = len(columns)
        self.n = 0
        self.capped = False
        self._buf: list[tuple] = []
        self._buf_bytes = 0
        self._since_commit = 0
        self._since_commit_bytes = 0
        # the content hash covers the column names too: the same values under other columns are another input
        # for a calculation that reuses results by hash
        self._hash = hashlib.sha256(json.dumps(columns, ensure_ascii=False).encode("utf-8", "surrogatepass"))
        cap = distinct_cap(len(columns))
        self._stats = [_ColumnStats(cap) for _ in columns]
        self.counts: dict = {"rows_with_src": 0, "bad_src": 0, "sources_cut": 0, "bad_cells": 0, "flags": {}}
        self._done = False
        placeholders = ", ".join("?" * (len(columns) + 3))
        self._insert = f"INSERT INTO {_qi(table)}(_row, {', '.join(_qi(c) for c in columns)}, _src, _cells) " \
                       f"VALUES({placeholders})"
        self.ws.conn.execute("BEGIN IMMEDIATE")

    def __enter__(self) -> "ResultWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._done:
            return
        if exc_type is None:
            self.close()
        else:
            self.abort()

    def add(self, row: Sequence, src: Any = None, cells: Any = None) -> bool:
        """Add one row (values in column order; missing trailing values are NULL). False once the safety cap is
        reached (the row is not kept, and the set will say it was cut)."""
        if self._done:
            raise WorkspaceError("This result set is finished.")
        if self.n >= self.max_rows or self.size > self.max_bytes:
            self.capped = True
            return False
        row = row if type(row) in (list, tuple) else list(row)
        if len(row) > self._width:
            # more values than columns: the ones past the last column are not kept, and that is said (stats and
            # the result's note), never silent; trailing empty values lose nothing and are not counted
            lost = sum(1 for v in row[self._width:] if v is not None and v != "")
            if lost:
                self.counts["rows_too_wide"] = self.counts.get("rows_too_wide", 0) + 1
                self.counts["values_cut"] = self.counts.get("values_cut", 0) + lost
            row = row[:self._width]
        vals = [_quiet(v) if type(v) is float else v if type(v) in _PLAIN or (type(v) is int and -_BIG <= v < _BIG) else _storable(v) for v in row]
        if len(vals) < self._width:
            vals += [None] * (self._width - len(vals))
        if src is None:
            refs: list[str] = []
        elif type(src) is str and _REF_FULL.match(src):
            refs = [src]                                  # the common case: one ref, as every view gives
        else:
            refs, bad = parse_src(src)
            self.counts["bad_src"] += bad
            if len(refs) > MAX_ROW_SOURCES:
                self.counts["sources_cut"] += len(refs) - MAX_ROW_SOURCES
                refs = refs[:MAX_ROW_SOURCES]
        if refs:
            self.counts["rows_with_src"] += 1
            src_text = '["' + '","'.join(refs) + '"]'      # refs hold only [a-z0-9:-]: no JSON escaping needed
        else:
            src_text = None
        cells_text = _clean_cells(cells, self.columns, self.counts, vals) if cells is not None else None
        self.n += 1
        size = 16 + (len(src_text) if src_text else 0) + (len(cells_text) if cells_text else 0)
        for st, v in zip(self._stats, vals):
            st.add(v)
            size += len(v) if type(v) is str or type(v) is bytes else 8
        self.size += size
        if size <= HASH_BY_REPR:
            self._hash.update(repr((vals, src_text, cells_text)).encode("utf-8", "surrogatepass"))
        else:
            self._hash_wide(vals, src_text, cells_text)
        self._buf.append((self.n, *vals, src_text, cells_text))
        self._buf_bytes += size
        if len(self._buf) >= CHUNK_ROWS or self._buf_bytes >= FLUSH_BYTES:
            self._flush()
        return True

    def _hash_wide(self, vals: list, src_text: str | None, cells_text: str | None) -> None:
        """A wide row into the content hash value by value: bytes and text as they are, without repr() (4 characters
        a byte for bytes), so a row of big values costs one pass over them. Which way a row is hashed depends only
        on its content, so the same content still gives the same hash."""
        up = self._hash.update
        up(b"\x00wide")
        for v in (*vals, src_text, cells_text):
            if type(v) is bytes:
                up(b"b%d:" % len(v))
                up(v)
            elif type(v) is str:
                data = v.encode("utf-8", "surrogatepass")
                up(b"s%d:" % len(data))
                up(data)
            else:
                up(b"v" + repr(v).encode() + b";")

    def _flush(self) -> None:
        if self._buf:
            self.ws.conn.executemany(self._insert, self._buf)
            self._since_commit += len(self._buf)
            self._since_commit_bytes += self._buf_bytes
            self._buf = []
            self._buf_bytes = 0
        if self._since_commit >= COMMIT_ROWS or self._since_commit_bytes >= COMMIT_BYTES:
            self.ws.conn.execute("COMMIT")      # still "writing": nobody sees the rows yet
            self.ws.conn.execute("BEGIN IMMEDIATE")
            self._since_commit = self._since_commit_bytes = 0

    def summaries(self) -> dict:
        return {c: st.as_dict() for c, st in zip(self.columns, self._stats)}

    def close(self, *, note: str = "", extra_stats: dict | None = None) -> ResultInfo:
        """Finish the set: it becomes visible, immutable, with its row count, stats and content hash."""
        if self._done:
            raise WorkspaceError("This result set is finished.")
        try:
            self._flush()
            state = "truncated" if self.capped else "ok"
            if self.capped and self.size > self.max_bytes:
                cap = {"chat": f"Stopped at this chat's storage budget for saved results "
                               f"({MAX_CHAT_BYTES // 1024 ** 3} GB) after {self.n:,} rows; more rows were not saved.",
                       "session": f"Stopped at this upload's storage budget for saved results "
                                  f"({MAX_SESSION_CHAT_BYTES // 1024 ** 3} GB) after {self.n:,} rows; more rows were "
                                  "not saved.",
                       "disk": f"Stopped because the disk is nearly full after {self.n:,} rows; more rows were not "
                               "saved."}.get(self.budget) or \
                      (f"Stopped at the safety cap of {self.max_bytes // 1024 ** 2:,} MB of data after {self.n:,} "
                       "rows; more rows were not saved.")
            elif self.capped:
                cap = f"Stopped at the safety cap of {self.max_rows:,} rows; more rows were not saved."
            if self.capped:
                note = f"{cap} {note}".strip()
            if self.counts.get("values_cut"):
                note = (f"{note} {self.counts['rows_too_wide']:,} rows had more values than the {self._width:,} "
                        f"columns; {self.counts['values_cut']:,} values past the last column were not kept.").strip()
            stats = {**self.counts, "columns": self.summaries(), **(extra_stats or {})}
            self.ws.conn.execute(
                "UPDATE results SET n_rows=?, state=?, note=?, stats=?, content_hash=?, pid=NULL WHERE id=?",
                (self.n, state, note[:2000], json.dumps(stats, ensure_ascii=False, default=str),
                 self._hash.hexdigest(), self.id))
            self.ws.conn.execute("COMMIT")
        except BaseException:
            self.abort()
            raise
        self._done = True
        log.info("workspace %s: result %d saved (%d rows, %d columns%s)", self.ws.chat_id[:6], self.id, self.n,
                 len(self.columns), ", capped" if self.capped else "")
        info = self.ws.info(self.name)
        assert info is not None
        return info

    def abort(self) -> None:
        """Drop the set and its rows (nothing of it stays visible)."""
        if self._done:
            return
        self._done = True
        self._buf = []
        c = self.ws.conn
        try:
            if c.in_transaction:
                c.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute(f"DROP TABLE IF EXISTS {_qi(self.table)}")
            c.execute("DELETE FROM results WHERE id=?", (self.id,))
            c.execute("COMMIT")
        except sqlite3.Error:
            try:
                c.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            log.warning("workspace %s: result %d not dropped (left for the next open)", self.ws.chat_id[:6], self.id)


_PLAIN = frozenset((str, float, type(None), bytes))     # stored as they are (int is range-checked)
_BIG = 2 ** 63


def _quiet(v: float) -> float:
    """A worked-out number without a float's noise, once, as it is saved: 27.189999999999998 (a sum of cents) is 27.19 in the chat, in
    the next query and in every file. A number written with that many digits, and an endless fraction, stay."""
    w = float(f"{v:.13g}")
    return w if len(repr(v)) - len(repr(w)) >= 5 else v


def _storable(v: Any) -> Any:
    if v is None or isinstance(v, (int, float, str, bytes)):
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, int) and not -2 ** 63 <= v < 2 ** 63:
            return str(v)
        return v
    if isinstance(v, (list, dict, tuple)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return str(v)


class ResultSource:
    """A saved result set as make_file's TableSource: columns, title, rows() (a fresh pass each call) and
    rows_with_source() ((values, provenance text) pairs)."""

    def __init__(self, ws: Workspace, info: ResultInfo, describe: Callable[[list[str]], str] | None):
        self.ws, self.info, self._describe = ws, info, describe
        self.columns = list(info.columns)
        self.title = info.title or info.name
        self.name = info.name

    def __len__(self) -> int:
        return self.info.n_rows

    def rows(self) -> Iterator[list]:
        for r in self.ws.iter_rows(self.info.name):
            yield r.values

    def rows_with_source(self) -> Iterator[tuple[list, str]]:
        for r in self.ws.iter_rows(self.info.name):
            yield r.values, (self._describe(r.src) if self._describe else "; ".join(r.src))


# ------------------------------------------------------------------------------------------------ dataset views
_ELIGIBLE = indexdb.eligible_sql("i")

# every data row of every table, with how many files hold it and which of them is the newest (pick = 1): the one that FIRST came last,
# so an old list somebody forwards again never stands above the newer one
_EACH_ROW = """WITH f AS (SELECT a.blob AS blob, min(i.date) AS newest FROM mail.attachments a
                                    JOIN mail.items i ON i.id = a.item_id
                                    WHERE a.blob IN (SELECT blob FROM ix.sheet_tabs) GROUP BY a.blob),
                         d AS (SELECT r.blob, r.tab, r.seg, r.row_no, r.cells, r.row_hash, t.header, t.title,
                                      row_number() OVER (PARTITION BY r.blob, t.header, r.row_hash
                                                         ORDER BY r.tab, r.seg, r.row_no) AS k
                               FROM ix.sheet_rows r JOIN ix.sheet_tables t
                                    ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg
                               WHERE t.kind = 'table' AND r.role = 'data'),
                         p AS (SELECT d.*, f.newest AS newest,
                                      row_number() OVER (PARTITION BY d.header, d.row_hash, d.k
                                                         ORDER BY f.newest DESC, d.blob, d.tab, d.seg) AS pick,
                                      count(*) OVER (PARTITION BY d.header, d.row_hash, d.k) AS copies
                               FROM d LEFT JOIN f ON f.blob = d.blob)
                      SELECT p.blob AS file_id, x.filename AS file_name, p.tab AS tab, b.name AS sheet,
                             p.seg AS table_id, p.row_no AS row_no, p.cells AS cells, p.header AS header,
                             p.title AS title, p.row_hash AS row_hash, p.copies AS copies,
                             substr(p.newest, 1, 10) AS file_date, p.k AS nth,
                             's:' || p.blob || ':' || p.tab || ':' || p.seg || ':' || p.row_no AS _src
                      FROM p JOIN ix.sheet_tabs b ON b.blob = p.blob AND b.tab = p.tab
                      LEFT JOIN ix.att_text x ON x.blob = p.blob"""

# name -> (needs, columns with a short meaning, SQL). needs: "" (mail.db), "ix" (any index), "sheets" (v4 index), "docs" (v8 index).
DATASET_VIEWS: dict[str, tuple[str, str, str]] = {
    "emails": ("", "id, date (UTC ISO), day/month/year (user's time zone), sender_name, sender_email, to_text, "
               "cc_text, subject, folder, conversation, parent_id (the email it is attached to), n_attachments, "
               "has_attachments, direction (sent|internal|external), type, body (whole plain text)",
               f"""SELECT i.id AS id, i.date AS date, ws_day(i.date) AS day, substr(ws_day(i.date), 1, 7) AS month,
                  CAST(substr(ws_day(i.date), 1, 4) AS INTEGER) AS year, i.sender_name AS sender_name,
                  lower(i.sender_email) AS sender_email, i.to_text AS to_text, i.cc_text AS cc_text,
                  i.subject AS subject, f.path AS folder, {{conv}} AS conversation, i.parent_item_id AS parent_id,
                  i.att_count AS n_attachments, (i.att_count > 0) AS has_attachments, i.direction AS direction,
                  i.item_type AS type, {{body_fn}}(i.body_text, i.body_full) AS body, 'e:' || i.id AS _src
                  FROM mail.items i LEFT JOIN mail.folders f ON f.id = i.folder_id {{conv_join}}
                  WHERE {_ELIGIBLE}"""),
    "items": ("", "id, type (mail|meeting|appointment|task|contact|note|post|report|...), date (UTC ISO), day (user's "
              "time zone), subject, sender_name, sender_email, folder, parent_id, start_at, end_at (UTC ISO: "
              "calendar items, meetings, tasks), all_day, location, recurrence, details (JSON: the item's own fields), "
              "fields_text, body: every item of the mailbox of any kind (emails holds only messages)",
              """SELECT i.id AS id, i.item_type AS type, i.date AS date, ws_day(i.date) AS day, i.subject AS subject,
                 i.sender_name AS sender_name, lower(i.sender_email) AS sender_email, f.path AS folder,
                 i.parent_item_id AS parent_id, i.start_at AS start_at, i.end_at AS end_at, i.all_day AS all_day,
                 i.location AS location, i.recurrence AS recurrence, i.details AS details,
                 i.extra_text AS fields_text, {body_fn}(i.body_text, i.body_full) AS body, 'e:' || i.id AS _src
                 FROM mail.items i LEFT JOIN mail.folders f ON f.id = i.folder_id WHERE i.dup_of IS NULL"""),
    "recipients": ("", "email_id, kind (to|cc|bcc), name, email",
                   f"""SELECT r.item_id AS email_id, r.kind AS kind, r.name AS name, lower(r.email) AS email,
                       'e:' || r.item_id AS _src
                       FROM mail.recipients r JOIN mail.items i ON i.id = r.item_id WHERE {_ELIGIBLE}"""),
    "attachments": ("", "email_id, file_id, name, type (extension), mime, size, inline (1 = a picture in the body)",
                    f"""SELECT a.item_id AS email_id, a.blob AS file_id, a.filename AS name, a.ext AS type,
                        a.mime AS mime, a.size AS size, a.inline AS inline,
                        CASE WHEN a.blob IS NULL THEN json_array('e:' || a.item_id)
                             ELSE json_array('e:' || a.item_id, 'f:' || a.blob) END AS _src
                        FROM mail.attachments a JOIN mail.items i ON i.id = a.item_id WHERE {_ELIGIBLE}"""),
    "email_search": ("", "id, terms, rank: full-text search over subject, people, body and attachment names "
                     "(WHERE terms MATCH 'word1 word2' / 'a OR b' / '\"exact phrase\"' / 'pref*'; ORDER BY rank: "
                     "best first); join emails ON emails.id = email_search.id for the rest",
                     f"""SELECT f.rowid AS id, f.fts AS terms, f.rank AS rank, 'e:' || f.rowid AS _src
                         FROM mail.fts f JOIN mail.items i ON i.id = f.rowid WHERE {_ELIGIBLE}"""),
    "files": ("ix", "file_id, name, type, status (ok|truncated|scanned|empty|locked|failed|...), chars, pages_read, "
              "pages_total, note, text (extracted text; capped per file; spreadsheets: read sheet_rows instead, a PDF's tables: "
              "pdf_records)",
              """SELECT t.blob AS file_id, t.filename AS name, t.ext AS type, t.status AS status, t.chars AS chars,
                 t.pages_read AS pages_read, t.pages_total AS pages_total, t.note AS note, t.text AS text,
                 'f:' || t.blob AS _src FROM ix.att_text t"""),
    "sheets": ("sheets", "file_id, file_name, tab (position from 0; -1 = a file that could not be read), sheet, "
               "hidden, status, note, n_rows, n_tables, title",
               """SELECT b.blob AS file_id, x.filename AS file_name, b.tab AS tab, b.name AS sheet, b.hidden AS hidden,
                  b.status AS status, b.note AS note, b.n_rows AS n_rows, b.n_tables AS n_tables, b.title AS title,
                  'f:' || b.blob AS _src
                  FROM ix.sheet_tabs b LEFT JOIN ix.att_text x ON x.blob = b.blob"""),
    "sheet_tables": ("sheets", "file_id, file_name, tab, sheet, table_id, kind (table|text), header (JSON list), "
                     "title, first_row, last_row, n_rows",
                     """SELECT t.blob AS file_id, x.filename AS file_name, t.tab AS tab, b.name AS sheet,
                        t.seg AS table_id, t.kind AS kind, t.header AS header, t.title AS title,
                        t.first_row AS first_row, t.last_row AS last_row, t.n_rows AS n_rows, 'f:' || t.blob AS _src
                        FROM ix.sheet_tables t JOIN ix.sheet_tabs b ON b.blob = t.blob AND b.tab = t.tab
                        LEFT JOIN ix.att_text x ON x.blob = t.blob"""),
    "sheet_rows": ("sheets", "file_id, file_name, tab, sheet, table_id, kind, row_no (the sheet's row number), role "
                   "(header|data|summary|note|text), cells (JSON list aligned to header), header (JSON list), "
                   "title, row_hash (the row's cells: equal rows in two files, or twice in one table, share it). "
                   "Records: kind='table' AND role IN ('data','summary'); cell(cells, header, 'Column name'). "
                   "A file sent again (a weekly tracker, a cumulative roster) repeats its rows: count or sum "
                   "records over sheet_records, not sheet_rows",
                   """SELECT r.blob AS file_id, x.filename AS file_name, r.tab AS tab, b.name AS sheet,
                      r.seg AS table_id, t.kind AS kind,
                      r.row_no AS row_no, r.role AS role, r.cells AS cells, t.header AS header, t.title AS title,
                      r.row_hash AS row_hash,
                      's:' || r.blob || ':' || r.tab || ':' || r.seg || ':' || r.row_no AS _src
                      FROM ix.sheet_rows r JOIN ix.sheet_tables t ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg
                      JOIN ix.sheet_tabs b ON b.blob = r.blob AND b.tab = r.tab
                      LEFT JOIN ix.att_text x ON x.blob = r.blob"""),
    "sheet_records": ("sheets", "file_id, file_name, tab, sheet, table_id, row_no, cells, header, title, row_hash, "
                      "copies, file_date (the day the file first came by email, never the period it is about: that is in its name, "
                      "its sheet or its rows): each data row of every table once across the files that repeat it (the "
                      "same header and cells in two versions of a file are one record, kept from the newest file; "
                      "copies = how many files hold it). A row twice in one file stays twice (two events, or a "
                      "copy: compare its cells). Count and sum records of the whole dataset here",
                      _EACH_ROW + " WHERE p.pick = 1"),
    "file_records": ("sheets", "the same columns: every data row of each file as that file holds it, also rows a newer file "
                     "repeats. For one file, or one file against another (who is in April's and not in March's)",
                     _EACH_ROW),
    "pdf_tables": ("docs", "file_id, file_name, page, table_id, header (JSON list), title, n_rows, note (what is not sure), "
                   "checked (what arithmetic says, or 'not settled'), file_date: the tables of PDF files",
                   """SELECT t.blob AS file_id, x.filename AS file_name, t.tab + 1 AS page, t.seg AS table_id, t.header AS header, t.title AS title,
                      t.n_rows AS n_rows, t.note AS note, t.checked AS checked, substr(d.first_at, 1, 10) AS file_date, 'f:' || t.blob AS _src
                      FROM ix.doc_tables t JOIN ix.doc_files d ON d.blob = t.blob LEFT JOIN ix.att_text x ON x.blob = t.blob
                      WHERE d.same_as IS NULL"""),
    "pdf_records": ("docs", "file_id, file_name, page, table_id, row_no (the line on the page), cells, header, title, note, checked, file_date: "
                    "each record of those tables, without totals. A document saved twice counts once; equal rows of two documents both count. "
                    "Join pdf_documents on file_id for number, date, party",
                    """SELECT r.blob AS file_id, x.filename AS file_name, r.tab + 1 AS page, r.seg AS table_id, r.row_no AS row_no, r.cells AS cells,
                       t.header AS header, t.title AS title, t.note AS note, t.checked AS checked, substr(d.first_at, 1, 10) AS file_date,
                       's:' || r.blob || ':' || r.tab || ':' || r.seg || ':' || r.row_no AS _src
                       FROM ix.doc_rows r JOIN ix.doc_tables t ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg
                       JOIN ix.doc_files d ON d.blob = r.blob LEFT JOIN ix.att_text x ON x.blob = r.blob
                       WHERE r.role = 'data' AND d.same_as IS NULL"""),
    "pdf_fields": ("docs", "file_id, file_name, page, line, label, value, file_date: what a PDF writes as 'Label: value'. One thing has many labels: "
                   "GROUP BY lower(label) shows them",
                   """SELECT f.blob AS file_id, x.filename AS file_name, f.tab + 1 AS page, f.line AS line, f.label AS label, f.value AS value,
                      substr(d.first_at, 1, 10) AS file_date, 'f:' || f.blob AS _src
                      FROM ix.doc_fields f JOIN ix.doc_files d ON d.blob = f.blob LEFT JOIN ix.att_text x ON x.blob = f.blob
                      WHERE d.same_as IS NULL"""),
    "pdf_documents": ("heads", "file_id, file_name, kind (invoice, quote, order, receipt, credit note, statement), number, doc_date (its OWN day of issue; file_date = when "
                      "emailed), total, letterhead (who it is from), billed_to, sent_by, direction, email_id, versions, version, family, repeat (1: sent again, nothing "
                      "changed), said ('revised' ...): one row per PDF document; NULL = not found",
                      """SELECT h.blob AS file_id, x.filename AS file_name, h.kind AS kind, h.number AS number, h.doc_date AS doc_date, substr(d.first_at, 1, 10) AS file_date,
                         h.total AS total, h.letterhead AS letterhead, h.billed_to AS billed_to, h.sent_by AS sent_by, h.direction AS direction, h.item_id AS email_id,
                         h.versions AS versions, h.version AS version, h.family AS family, EXISTS(SELECT 1 FROM ix.doc_heads p WHERE p.family = h.family AND
                         p.version < h.version AND p.total = h.total AND p.doc_date IS h.doc_date) AS repeat, h.said AS said, 'f:' || h.blob AS _src
                         FROM ix.doc_heads h JOIN ix.doc_files d ON d.blob = h.blob LEFT JOIN ix.att_text x ON x.blob = h.blob"""),
    "sheet_cells": ("sheets", "file_id, tab, sheet, table_id, row_no, role, col (from 1), column_name (its "
                    "header name), value: one row per non-empty cell",
                    """SELECT r.blob AS file_id, r.tab AS tab, b.name AS sheet, r.seg AS table_id, r.row_no AS row_no,
                       r.role AS role, CAST(c.key AS INTEGER) + 1 AS col,
                       json_extract(t.header, '$[' || c.key || ']') AS column_name, c.value AS value,
                       's:' || r.blob || ':' || r.tab || ':' || r.seg || ':' || r.row_no AS _src
                       FROM ix.sheet_rows r JOIN ix.sheet_tables t ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg
                       JOIN ix.sheet_tabs b ON b.blob = r.blob AND b.tab = r.tab, json_each(r.cells) c
                       WHERE c.value IS NOT NULL AND c.value <> ''"""),
    "people": ("ix", "email, name, names (JSON list), domain, kind (owner|internal|external|freemail|role), phones "
               "(JSON list), n_from, n_to, first_at, last_at: every address seen in the mail",
               """SELECT p.email AS email, p.name AS name, p.names AS names, p.domain AS domain, p.kind AS kind,
                  p.phones AS phones, p.n_from AS n_from, p.n_to AS n_to, p.first_at AS first_at,
                  p.last_at AS last_at, NULL AS _src FROM ix.people p"""),
    "person_emails": ("ix", "person (address), email_id, role: which emails each address sent or received",
                      """SELECT p.email AS person, x.item_id AS email_id, x.role AS role, 'e:' || x.item_id AS _src
                         FROM ix.person_items x JOIN ix.people p ON p.pid = x.pid"""),
    "contacts": ("", "id, name, first_name, last_name, company, job_title, department, emails (JSON list), "
                 "phones (JSON object), addresses (JSON object), web_page: the address book",
                 """SELECT i.id AS id, coalesce(nullif(json_extract(i.details, '$.name'), ''), i.subject) AS name,
                    json_extract(i.details, '$.first_name') AS first_name,
                    json_extract(i.details, '$.last_name') AS last_name,
                    json_extract(i.details, '$.company') AS company,
                    json_extract(i.details, '$.job_title') AS job_title,
                    json_extract(i.details, '$.department') AS department,
                    json_extract(i.details, '$.emails') AS emails, json_extract(i.details, '$.phones') AS phones,
                    json_extract(i.details, '$.addresses') AS addresses,
                    json_extract(i.details, '$.web_page') AS web_page, 'e:' || i.id AS _src
                    FROM mail.items i WHERE i.item_type = 'contact' AND i.dup_of IS NULL
                    AND json_valid(i.details)"""),
    "found_people": ("ix", "name, emails (JSON list), phones (JSON list), how, file_id, email_id: people found in "
                     "attached documents and subjects",
                     """SELECT c.name AS name, c.emails AS emails, c.phones AS phones, c.how AS how, c.blob AS file_id,
                        c.item_id AS email_id,
                        CASE WHEN c.blob IS NOT NULL THEN json_array('e:' || c.item_id, 'f:' || c.blob)
                             ELSE 'e:' || c.item_id END AS _src
                        FROM ix.candidates c"""),
}

_HELPERS = [
    ("num(x)", "a number written any way ('$1,234.50', '(1,200)', '1.234,5', '12%' -> 12, '120k'); NULL if not one"),
    ("find_num(text)", "the first number in free text"),
    ("percent(x)", "'12%' -> 0.12"),
    ("currency(x)", "'USD', 'EUR', ... or '$'"),
    ("per(x)", "the period a rate is written per: 'hour', 'day', 'week', 'month', 'year' ('$90/hr' -> 'hour', "
               "'$110K/PA' -> 'year'), NULL when none: compare, sum or average amounts only within one per() and "
               "one currency(), never an hourly rate with a yearly one"),
    ("iso_date(x [, 'dmy'|'mdy'])", "'YYYY-MM-DD' from any written day (month first unless it cannot be)"),
    ("iso_datetime(x)", "'YYYY-MM-DDTHH:MM:SS'"),
    ("iso_month(x)", "'YYYY-MM'"),
    ("iso_year(x)", "the year, as a number (2024): compare it with a number, iso_year(x) = 2024, never '2024'"),
    ("excel_date(n)", "an Excel day number as a day"),
    ("days_between(a, b)", "days from a to b"),
    ("email_day(date)", "an email's UTC date as the user's day"),
    ("name_key(x)", "the same key for 'Ravi Kumar', 'Ravi K. Kumar' and 'KUMAR, RAVI'; two people can share one: compare what else the rows say"),
    ("norm(x)", "lowercased, accents and extra spaces removed"),
    ("loose(x)", "norm() without punctuation or spaces"),
    ("email_of(x) / domain_of(x)", "the first address in text / its domain"),
    ("phone_key(x)", "a phone as +digits"),
    ("x REGEXP 'pattern'", "Python regular expression found anywhere (also regexp(pattern, x, 'i'))"),
    ("regex_find(x, pattern [, group [, flags]]), regex_count(x, pattern)", "first match / number of matches"),
    ("cell(cells, header, 'Column')", "a spreadsheet row's value by its column name"),
    ("src_union(_src)", "aggregate: every source of the grouped rows"),
]
_FUNCTION_NAMES = frozenset(("num", "find_num", "percent", "currency", "per", "iso_date", "iso_datetime", "iso_month",
                             "iso_year", "excel_date", "days_between", "email_day", "name_key", "norm", "loose",
                             "email_of", "domain_of", "phone_key", "regexp", "regex_find", "regex_count", "cell",
                             "src_union", "ws_day", "ws_body", "ws_period"))
_RAW_TABLE_NAMES = _raw_tables()


# Queries that work as they stand but for their column names: what questions most often need, and what a query written
# from the column list alone most often gets wrong. (LinkedIn's data bot gave half as many good answers without its
# examples: arxiv.org/abs/2507.14372.) Each is run by a test.
SQL_EXAMPLES = (
    ("a total for each in one file, amounts written as text",
     "SELECT group_concat(DISTINCT cell(cells, header, 'Name')) AS name, SUM(num(cell(cells, header, 'Amount'))) AS total, COUNT(*) AS n, "
     "src_union(_src) AS _src FROM file_records WHERE file_id = 1234 AND cell(cells, header, 'Name') <> '' "
     "GROUP BY name_key(cell(cells, header, 'Name'))"),
    ("the newest row of each",
     "SELECT name, status, file_date, _src FROM (SELECT cell(cells, header, 'Name') AS name, cell(cells, header, "
     "'Status') AS status, file_date, _src, row_number() OVER (PARTITION BY name_key(cell(cells, header, 'Name')) "
     "ORDER BY file_date DESC, row_no DESC) AS k FROM sheet_records) WHERE k = 1 AND name <> ''"),
)
# told only where the mailbox has PDF tables
PDF_EXAMPLES = (
    ("the lines of PDF invoices with each one's number",
     "SELECT r.file_name, d.number, d.doc_date, cell(r.cells, r.header, 'Description') AS what, num(cell(r.cells, r.header, 'Amount')) AS amount, "
     "r.checked, r._src FROM pdf_records r LEFT JOIN pdf_documents d ON d.file_id = r.file_id WHERE cell(r.cells, r.header, 'Amount') <> ''"),
)


def available_views(conn: sqlite3.Connection) -> list[str]:
    """The dataset views a query connection has (it depends on the index: none, version 2, version 4)."""
    have_ix = indexdb.has_index(conn)
    have_sheets = have_ix and indexdb.has_sheets(conn)
    have_docs = have_ix and indexdb.has_docs(conn)
    have_heads = have_docs and documents.has(conn)
    out = []
    for name, (needs, _cols, _sql) in DATASET_VIEWS.items():
        if needs == "ix" and not have_ix or needs == "sheets" and not have_sheets or needs == "docs" and not have_docs \
                or needs == "heads" and not have_heads:
            continue
        out.append(name)
    return out


def schema_text(views: Sequence[str] | None = None) -> str:
    """The compact description of the SQL tool for the AI: views with their columns, helper functions, rules."""
    names = list(views) if views is not None else list(DATASET_VIEWS)
    lines = ["Read-only SQL (SQLite) over the whole dataset and this chat's saved results. Views:"]
    for name in names:
        if name in DATASET_VIEWS:
            lines.append(f"- {name}: {DATASET_VIEWS[name][1]}")
    lines.append("Every view and saved result has _src (the row's evidence): keep it in your SELECT "
                 "(or src_union(_src) when grouping) so rows keep their sources. Saved results are views by name.")
    lines.append("Helpers: " + "; ".join(f"{sig}: {what}" for sig, what in _HELPERS))
    lines.append("Prefer JOIN or x [NOT] IN (SELECT ...) to correlated subqueries ([NOT] EXISTS (... WHERE "
                 "a.file_id = s.file_id)): the views have no indexes, so a correlated subquery rescans per row.")
    lines.append("One SELECT or WITH statement; the whole output is saved as a new result.")
    if "file_records" in names:
        lines.append("Examples (put the tables' own column names; a file's number as a RESULT writes it, @1234, is its id): "
                     + "; ".join(f"{what}: {sql}" for what, sql in (*SQL_EXAMPLES, *(PDF_EXAMPLES if "pdf_records" in names else ()))))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------ the SQL tool
@dataclass
class SqlResult:
    ok: bool
    text: str                                   # for the AI: masked, compact
    error: str = ""
    info: ResultInfo | None = None
    columns: list[str] = field(default_factory=list)
    preview: list[list[str]] = field(default_factory=list)      # masked cell texts of the first rows
    summaries: dict = field(default_factory=dict)
    seconds: float = 0.0
    capped: bool = False
    provenance: str = ""                        # "_src" | "email_id" | "sheet ids" | "file_id" | ""
    notes: list[str] = field(default_factory=list)     # the app's own notes on this query (masked), for APP NOTEs
    read: set[str] = field(default_factory=set)         # the emails and files it rests on, also of a total ("e:12", "f:<blob>", "s:<blob>")


class _Guard:
    """The authorizer and progress handler of one query, with what they saw (for clear messages and lineage)."""

    ALLOWED_DBS = frozenset(("temp", "mail", "ix", "ws", "main"))
    DENIED_TABLES = frozenset(("sqlite_dbpage", "dbstat", "sqlite_stmt"))
    DENIED_FUNCTIONS = frozenset(("load_extension", "fts3_tokenizer", "readfile", "writefile", "edit", "fsdir",
                                  "zipfile", "sqlar_compress", "sqlar_uncompress", "sqlite_offset"))
    _ACTIONS = {sqlite3.SQLITE_ATTACH: "ATTACH", sqlite3.SQLITE_DETACH: "DETACH", sqlite3.SQLITE_PRAGMA: "PRAGMA",
                sqlite3.SQLITE_TRANSACTION: "transactions", sqlite3.SQLITE_SAVEPOINT: "savepoints",
                sqlite3.SQLITE_INSERT: "writing", sqlite3.SQLITE_UPDATE: "writing", sqlite3.SQLITE_DELETE: "writing"}

    def __init__(self, deadline: float, should_stop: Callable[[], bool] | None):
        self.deadline = deadline
        self.should_stop = should_stop
        self.denied: str = ""
        self.read_tables: set[tuple[str, str]] = set()
        self.timed_out = False
        self.stopped = False
        self.function_error = ""
        self.armed = False
        self.sources_cut = 0            # sources src_union() could not keep (past MAX_ROW_SOURCES in one group)

    def authorize(self, action: int, a1, a2, db, src) -> int:
        if not self.armed:
            return sqlite3.SQLITE_OK
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if (db is None or db in self.ALLOWED_DBS) and str(a1 or "").lower() not in self.DENIED_TABLES:
                self.read_tables.add((db or "", a1 or ""))
                return sqlite3.SQLITE_OK
            self.denied = self.denied or f"reading {a1}"
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            if str(a2 or "").lower() in self.DENIED_FUNCTIONS:
                self.denied = self.denied or f"the function {a2}"
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA and str(a1 or "").lower() == "data_version" and a2 is None:
            return sqlite3.SQLITE_OK        # read by FTS5 itself when a full-text table is queried
        self.denied = self.denied or self._ACTIONS.get(action, "changing the database")
        return sqlite3.SQLITE_DENY

    def progress(self) -> int:
        if time.monotonic() > self.deadline:
            self.timed_out = True
            return 1
        if self.should_stop is not None and self.should_stop():
            self.stopped = True
            return 1
        return 0


def _strip_comments(sql: str) -> str:
    """The query without leading comments and spaces (to read its first word)."""
    s = sql.lstrip()
    while True:
        if s.startswith("--"):
            nl = s.find("\n")
            s = "" if nl < 0 else s[nl + 1:].lstrip()
        elif s.startswith("/*"):
            end = s.find("*/")
            s = "" if end < 0 else s[end + 2:].lstrip()
        else:
            return s


def _check_query(query: str) -> str:
    """"" when the text is one SELECT/WITH/VALUES statement, else why not (the authorizer checks everything else)."""
    if not isinstance(query, str) or not query.strip():
        return "The query is empty."
    if len(query) > MAX_SQL_CHARS:
        return f"The query is longer than {MAX_SQL_CHARS:,} characters."
    if "\x00" in query:
        return "The query holds a NUL character."
    first = re.match(r"[A-Za-z]+", _strip_comments(query))
    if not first or first.group(0).upper() not in ("SELECT", "WITH", "VALUES"):
        return "Only one SELECT (or WITH ... SELECT) statement can be run: the data can be read, never changed."
    return ""


class _SrcUnion:
    """Aggregate src_union(_src): the sources of every grouped row, each once (capped per row like any row's
    sources; what is cut is counted on the query's guard, so the result's stats and the AI are told)."""

    guard: "_Guard | None" = None       # set on the subclass _register makes for one query

    def __init__(self) -> None:
        self.refs: dict[str, None] = {}
        self.cut = 0

    def step(self, value) -> None:
        refs, _bad = parse_src(value)
        for r in refs:
            if len(self.refs) >= MAX_ROW_SOURCES:
                self.cut += 1
            else:
                self.refs[r] = None

    def finalize(self):
        if self.cut and self.guard is not None:
            self.guard.sources_cut += self.cut
        return json.dumps(list(self.refs), separators=(",", ":")) if self.refs else None


class _ValueTooBig(Exception):
    """A helper's output would pass MAX_VALUE_BYTES (told to the AI like SQLite's own "too big")."""


def _body(text, full):
    """An email's whole text: body_full (zlib) when there is one, else body_text. Inflated with a cap: SQLite's
    length limit is checked only after a function returns, so an unbounded inflate of a crafted blob (16 MB can
    inflate to 16 GB) would fill memory first. The function is registered under a random name per connection, used
    only by the dataset views, so a query cannot hand it a blob of its own (the cap is the second wall)."""
    if full:
        try:
            d = zlib.decompressobj()
            out = d.decompress(full, MAX_VALUE_BYTES + 1)
        except (zlib.error, TypeError):
            return text or ""
        if len(out) > MAX_VALUE_BYTES:
            raise _ValueTooBig()
        return out.decode("utf-8", "replace")
    return text or ""


def _register(conn: sqlite3.Connection, guard: _Guard, tz_min: int) -> str:
    """Register the helpers on a query connection. Returns the random name the email-body function has on it."""
    def safe(fn):
        def run(*args):
            try:
                return fn(*args)
            except _ValueTooBig:
                guard.function_error = guard.function_error or \
                    f"a value grew past {MAX_VALUE_BYTES // (1024 * 1024)} MB; narrow the query"
                raise
            except values.RegexTimeout as exc:     # the RegexClock run_sql set: the query's own time limit
                if exc.reason == "stop":
                    guard.stopped = True
                else:
                    guard.timed_out = True
                raise
            except values.PatternError as exc:
                guard.function_error = guard.function_error or f"regular expression refused: {exc}"
                raise
            except Exception as exc:          # a helper never takes the query down with a wrong type
                guard.function_error = guard.function_error or f"{fn.__name__}: {type(exc).__name__}"
                raise
        run.__name__ = getattr(fn, "__name__", "helper")
        return run

    def day(iso):
        return (textutil.email_day(str(iso), tz_min) or None) if iso else None

    def regexp(pattern, text, flags=""):
        return values.regexp(pattern, text, flags or "")

    def regex_find(text, pattern, group=0, flags=""):
        return values.regex_find(text, pattern, group, flags or "")

    def regex_count(text, pattern, flags=""):
        return values.regex_count(text, pattern, flags or "")

    def iso_date(x, order=""):
        return values.to_date(x, order or "")

    det = {"deterministic": True}
    for name, n, fn in [
        ("num", 1, values.to_number), ("find_num", 1, values.find_number), ("percent", 1, values.percent),
        ("currency", 1, values.currency), ("per", 1, values.per), ("iso_date", 1, iso_date), ("iso_date", 2, iso_date),
        ("iso_datetime", 1, values.to_datetime), ("iso_datetime", 2, values.to_datetime),
        ("iso_month", 1, values.to_month), ("iso_month", 2, values.to_month), ("iso_year", 1, values.to_year),
        ("iso_year", 2, values.to_year), ("excel_date", 1, values.excel_date),
        ("days_between", 2, values.days_between), ("name_key", 1, values.name_key), ("norm", 1, values.norm),
        ("loose", 1, values.loose), ("email_of", 1, values.email_of), ("domain_of", 1, values.domain_of),
        ("phone_key", 1, values.phone_key), ("regexp", 2, regexp), ("regexp", 3, regexp),
        ("regex_find", 2, regex_find), ("regex_find", 3, regex_find), ("regex_find", 4, regex_find),
        ("regex_count", 2, regex_count), ("regex_count", 3, regex_count), ("cell", 3, values.cell),
        ("email_day", 1, day), ("ws_day", 1, day), ("ws_period", 3, _period_named),
    ]:
        conn.create_function(name, n, safe(fn), **det)
    body_fn = "ws_body_" + os.urandom(8).hex()        # unknown to the query: only the views can call it
    conn.create_function(body_fn, 2, safe(_body), **det)
    conn.create_aggregate("src_union", 1, type("SrcUnion", (_SrcUnion,), {"guard": guard}))
    return body_fn


def _set_limits(conn: sqlite3.Connection, n_attached: int) -> None:
    if hasattr(conn, "setlimit"):
        conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, n_attached)
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_CHARS * 4 + 1000)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, max(MAX_COLUMNS * 2, 2000))
        conn.setlimit(sqlite3.SQLITE_LIMIT_WORKER_THREADS, 0)
        conn.setlimit(sqlite3.SQLITE_LIMIT_TRIGGER_DEPTH, 1)


_HEAP_LOCK = threading.Lock()
_HEAP_SET = [False]
_SQL_SLOTS = threading.BoundedSemaphore(SQL_SLOTS)


def _set_heap_limit(conn: sqlite3.Connection) -> None:
    with _HEAP_LOCK:
        if not _HEAP_SET[0]:
            conn.execute(f"PRAGMA hard_heap_limit={MAX_SQLITE_HEAP}")
            _HEAP_SET[0] = True


def open_query_connection(ws: Workspace, guard: _Guard, tz_min: int = 0, query: str = "") -> tuple[sqlite3.Connection, list[str]]:
    """A connection for one query (see the module notes): the sources attached read-only, the dataset views and
    one view per result set, helpers, limits, then the authorizer and the time limit. Returns (conn, views). query: the
    one it is for; one that adds up documents gets each document once (documents.once)."""
    # URI mode: the databases are attached by read-only URIs (a plain connection would take "file:..." as a name)
    conn = sqlite3.connect("file::memory:", uri=True, check_same_thread=False, isolation_level=None, factory=_Conn)
    try:
        if hasattr(conn, "enable_load_extension"):
            conn.enable_load_extension(False)
        if hasattr(conn, "setconfig"):
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        conn.execute(f"PRAGMA cache_size=-{QUERY_CACHE_KIB}")
        conn.execute(f"PRAGMA temp.cache_size=-{QUERY_CACHE_KIB}")
        conn.execute("PRAGMA temp_store=FILE")
        conn.execute("PRAGMA mmap_size=0")
        n = 0
        conn.execute("ATTACH DATABASE ? AS mail", (indexdb.ro_uri(ws.session_dir / "mail.db"),))
        n += 1
        if indexdb.readable(ws.session_dir):
            conn.execute("ATTACH DATABASE ? AS ix", (indexdb.ro_uri(indexdb.db_path(ws.session_dir)),))
            conn.index_path = str(indexdb.db_path(ws.session_dir))
            n += 1
        conn.execute("ATTACH DATABASE ? AS ws", (indexdb.ro_uri(ws.path),))
        n += 1
        for name in ("mail", "ws") + (("ix",) if n == 3 else ()):
            conn.execute(f"PRAGMA {name}.cache_size=-{QUERY_CACHE_KIB}")
        # SQLite's heap for this process (shared by every connection, see SQL_SLOTS): set once, the same value
        # each time (SQLite only ever lowers it); a query past it fails with MemoryError.
        _set_heap_limit(conn)
        body_fn = _register(conn, guard, tz_min)
        views = available_views(conn)
        have_flags = indexdb.has_index(conn)
        copy = documents.once(query)
        for name in views:
            sql = DATASET_VIEWS[name][2].replace("{body_fn}", body_fn)
            if name == "pdf_documents" and copy:
                sql += f" WHERE NOT {copy}"
            if name == "emails":
                sql = sql.replace("{conv}", "coalesce(g.conv, i.thread_key)" if have_flags else "i.thread_key")
                sql = sql.replace("{conv_join}", "LEFT JOIN ix.item_flags g ON g.item_id = i.id" if have_flags else "")
            conn.execute(f"CREATE TEMP VIEW {_qi(name)} AS {sql}")
        for name, tbl in conn.execute("SELECT name, tbl FROM ws.results WHERE state IN ('ok','truncated')").fetchall():
            # a name reserved after it was saved (a workspace made before) gets no view: it would hide what the
            # name now means; that result is still read as ws.rs_<id>
            if not reserved_name(name):
                conn.execute(f"CREATE TEMP VIEW {_qi(name)} AS SELECT * FROM ws.{_qi(tbl)}")
        _set_limits(conn, n)
        conn.execute("PRAGMA query_only=1")
        conn.set_authorizer(guard.authorize)
        conn.set_progress_handler(guard.progress, PROGRESS_OPS)
        guard.armed = True
        return conn, views
    except BaseException:
        conn.close()
        raise


def _provenance(columns: list[str]) -> tuple[list[int], Callable[[tuple], Any] | None, str]:
    """(indexes of _src columns, a function making a row's refs from id columns when there is none, its name)."""
    low = [c.lower() for c in columns]
    srcs = [i for i, c in enumerate(low) if c == "_src"]
    if srcs:
        return srcs, None, "_src"
    if "email_id" in low:
        k = low.index("email_id")
        return [], (lambda r: r[k]), "email_id"
    if "file_id" in low:
        f = low.index("file_id")
        if all(x in low for x in ("tab", "table_id", "row_no")):
            t, s, n = low.index("tab"), low.index("table_id"), low.index("row_no")
            return [], (lambda r: f"s:{r[f]}:{r[t]}:{r[s]}:{r[n]}" if r[f] and None not in (r[t], r[s], r[n])
                        else (f"f:{r[f]}" if r[f] else None)), "sheet ids"
        return [], (lambda r: f"f:{r[f]}" if r[f] else None), "file_id"
    return [], None, ""


_IDENT = r'(?:"(?:[^"]|"")+"|\[[^\]]+\]|`[^`]+`|[A-Za-z_][A-Za-z0-9_$]*)'
_ALIAS_RE = re.compile(rf"(?<![\w.\"'\]`])(?:{_IDENT}\s*\.\s*)?({_IDENT})\s+AS\s+({_IDENT}|'(?:[^']|'')+')", re.I)


def _unquote(ident: str) -> str:
    if ident[:1] in "\"'`[":
        inner = ident[1:-1]
        return inner.replace('""', '"') if ident[0] == '"' else inner.replace("''", "'")
    return ident


def _aliases(query: str) -> dict[str, list[str]]:
    """Plain renames in a query's text, `column AS alias` (or `t.column AS "Alias"`), by the column's lowercased
    name: how per-cell evidence keyed by a source column finds the output column it became."""
    out: dict[str, list[str]] = {}
    for col, alias in _ALIAS_RE.findall(query or ""):
        out.setdefault(_unquote(col).lower(), []).append(_unquote(alias))
    return out


class _CellMap:
    """Carries the _cells of a query's rows over to its output columns. _cells is keyed by the source result's
    column names; a query renames columns (`amount AS "Amount (USD)"`) and a join gives two of the same name
    (amount, amount_2). The candidate output columns of an entry are, in order: the columns selected just before
    its _cells column (as `SELECT a.*, b.*` gives them: each result's columns, then its _src and _cells), any output
    column of that name, then the query's plain renames (`col AS alias`). An entry goes to the first candidate that
    holds the very value it was written for (its fingerprint "h", value_hash): a name alone proves nothing, since a
    query can give a source column's name to another value (swapped aliases, coalesce() from another table, a
    literal). Entries with no such column (the value was changed, computed or dropped) and entries without a
    fingerprint (_cells written by hand in the query) are not kept, and are counted with their flags so the AI is
    told what evidence the output lost."""

    def __init__(self, raw_cols: list[str], keep: list[int], out_cols: list[str], cells_idx: list[int], query: str):
        out_of = dict(zip(keep, out_cols))
        self.pos = {c: k for k, c in enumerate(out_cols)}
        self.anywhere: dict[str, str] = {}
        for i in keep:
            self.anywhere.setdefault(raw_cols[i].lower(), out_of[i])
        self.renamed = {src: [self.anywhere[a.lower()] for a in names if a.lower() in self.anywhere]
                        for src, names in _aliases(query).items()}
        self.parts: list[dict[str, str]] = []
        prev = -1
        for p in cells_idx:
            seg: dict[str, str] = {}
            for i in range(prev + 1, p):
                if i in out_of:
                    seg.setdefault(raw_cols[i].lower(), out_of[i])
            self.parts.append(seg)
            prev = p
        self._cache: dict[tuple[int, str], list[str]] = {}

    def _targets(self, k: int, key: str) -> list[str]:
        got = self._cache.get((k, key))
        if got is None:
            low = key.lower()
            got = [c for c in (self.parts[k].get(low), self.anywhere.get(low), *self.renamed.get(low, ())) if c]
            got = self._cache[(k, key)] = list(dict.fromkeys(got))
        return got

    def row(self, parts: list, counts: dict, vals: Sequence) -> dict | None:
        """One row's _cells keyed by output column (vals: the row's output values, in column order). An entry is
        kept only on a column holding its own value; a second entry for the same column is dropped and counted."""
        out: dict = {}
        hashes: dict[str, str] = {}
        for k, p in enumerate(parts):
            if p is None or p == "":
                continue
            if isinstance(p, str):
                try:
                    p = json.loads(p)
                except ValueError:
                    counts["bad_cells"] += 1
                    continue
            if not isinstance(p, dict):
                counts["bad_cells"] += 1
                continue
            for key, entry in p.items():
                want = entry.get("h") if isinstance(entry, dict) else None
                col = None
                if isinstance(want, str):
                    for cand in self._targets(k, str(key)):
                        if cand not in hashes:
                            hashes[cand] = value_hash(vals[self.pos[cand]])
                        if hashes[cand] == want:
                            col = cand
                            break
                if col is None:
                    counts["cells_unmatched"] = counts.get("cells_unmatched", 0) + 1
                    _count_dropped(counts, str(key), entry)
                elif col in out:
                    _count_dropped(counts, col, entry)
                else:
                    out[col] = entry
        return out or None


def _count_dropped(counts: dict, col: str, entry: Any) -> None:
    """Per-cell evidence that could not be kept: counted (bad_cells, as before), with its flag and column."""
    counts["bad_cells"] += 1
    counts["cells_dropped"] = counts.get("cells_dropped", 0) + 1
    flag = entry.get("flag") if isinstance(entry, dict) else None
    if flag in FLAGS:
        fl = counts.setdefault("cells_dropped_flags", {})
        fl[flag] = fl.get(flag, 0) + 1
    names = counts.setdefault("cells_dropped_columns", [])
    if col not in names and len(names) < 10:
        names.append(str(col)[:120])


def _clip(v: Any, n: int = PREVIEW_CELL) -> str:
    if v is None:
        return ""
    if isinstance(v, bytes):
        return f"<{len(v):,} bytes>"
    s = " ".join(str(v).split())
    return s if len(s) <= n else s[:n - 1] + "…"


_NAMED_AS = re.compile(r"\bas\s+(\"[^\"]+\"|[^\W\d]\w*)|(?<=\))\s*(?!(?:as|from|where|and|or|then|else|end|when|over|on|join|left|inner|cross|group|order|limit|union|except|intersect|"
                       r"is|in|not|like|between|collate|using|having|asc|desc|filter|escape|glob|regexp|match)\b)([^\W\d]\w*)", re.I)
_ONLY_COUNTED = re.compile(r"\b(?:count|sum|avg|total|length|exists|round)\s*\(|\bis\s+(?:not\s+)?null\b|[=<>]|\blike\b", re.I)


_TOKEN_NAMES = {"DL": "driver's license", "BANK": "bank account", "VISA_NO": "visa no", "A_NUMBER": "A number"}


def _ids_named(cols: list[str], query: str) -> list[str]:
    """The result's columns, one that holds ID numbers under another name (cell(cells, header, 'SSN') AS id_no) named for them ("id_no (SSN)"): every
    later step hides an ID column's values by its name, so the name must say it."""
    bare, called = filerows._bare(query), {}
    for m in _NAMED_AS.finditer(bare):
        at = m.start(1) if m.group(1) else m.start(2)
        name = query[at:m.end()].strip('"')
        lo, depth = m.start(), 0
        while lo > 0:                                   # back to where this column's expression begins
            ch = bare[lo - 1]
            if depth == 0 and (ch in ",(" or re.search(r"\b(?:select|distinct)$", bare[max(0, lo - 8):lo], re.I)):
                break
            depth += {")": 1, "(": -1}.get(ch, 0)
            lo -= 1
        what = query[lo:m.start()]
        if _ONLY_COUNTED.search(bare[lo:m.start()]):
            continue
        for x in [*re.findall(r"'((?:[^']|'')+)'|\"([^\"]+)\"", what), *((w, "") for w in re.findall(r"[^\W\d]\w*", bare[lo:m.start()]))]:
            word = x[0] or x[1]
            if token := query_token(word) or called.get(word.casefold()):
                called[name.casefold()] = token
                break
    out = []
    for c in cols:
        token = None if column_token(c) else query_token(c) or called.get(str(c).casefold())
        out.append(f"{c} ({_TOKEN_NAMES.get(token, token)})" if token else c)
    return out


def _preview_row(columns: Sequence[str], vals: Sequence[Any], mask: Callable[[str], str] | None) -> list[str]:
    """A preview row for the AI, masked before it is put on one line: the whole value is masked (a text's table
    layout, header over values, is still there), every value of an ID column (by name) is its token, and so are the
    cells of sheet_rows' JSON lists under an ID header and sheet_cells' values of an ID column (mask.mask_row)."""
    if mask is None:
        return [_clip(v) for v in vals]
    texts = [v if v is None or isinstance(v, bytes) else values.plain_number(v)[:PREVIEW_CELL * 4 + 2000] for v in vals]
    return [_clip(v) for v in mask_row(list(columns), texts, mask)]


def _num_text(v: Any) -> str:
    """A summary number as the AI should read it: 6626 not 6626.0, 0.1 + 0.2 as 0.3, never 1e+16 for a sum."""
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return f"{int(v)}"
        return f"{v:.10g}" if abs(v) < 1e15 else f"{v:.15g}"
    return str(v)


def _summary_line(name: str, s: dict) -> str:
    parts = [f"{s.get('filled', 0):,} filled", f"{s.get('distinct')} distinct" if isinstance(s.get("distinct"), str)
             else f"{s.get('distinct', 0):,} distinct"]
    if s.get("numbers"):
        nu = s["numbers"]
        parts.append(f"numbers {nu['n']:,}: min {_num_text(nu['min'])}, max {_num_text(nu['max'])}, "
                     f"sum {_num_text(nu['sum'])}")
    if s.get("dates"):
        d = s["dates"]
        parts.append(f"dates {d['n']:,}: {d['min']} to {d['max']}")
    if s.get("numbers_as_text"):
        parts.append(f"{s['numbers_as_text']:,} numbers written as text (use num())")
    return f"- {name}: " + ", ".join(parts)


def _ai_text(info: ResultInfo, preview: list[list[str]], summaries: dict, seconds: float, provenance: str,
             capped: bool) -> str:
    cols = info.columns
    lines = [f"Saved as result \"{info.name}\": {info.n_rows:,} rows, {len(cols)} columns, in {seconds:.2f} s."]
    if capped:
        lines.append(f"WARNING: {info.note}")
    st = info.stats
    if provenance:
        lines.append(f"Row sources kept for {st.get('rows_with_src', 0):,} of {info.n_rows:,} rows (from {provenance}).")
    else:
        lines.append("The rows keep no sources: add _src (or src_union(_src) when grouping) to keep evidence.")
    if st.get("bad_src"):
        lines.append(f"{st['bad_src']:,} _src values were not source references and were left out.")
    if st.get("sources_cut"):
        lines.append(f"WARNING: {st['sources_cut']:,} sources past {MAX_ROW_SOURCES:,} per row were not kept "
                     "(group into smaller groups to keep them all).")
    if st.get("cells"):
        fl = ", ".join(f"{k} {v:,}" for k, v in sorted(st.get("flags", {}).items()))
        lines.append(f"Per-cell evidence kept for {st['cells']:,} cells" + (f" (flags: {fl})." if fl else "."))
    if st.get("cells_dropped"):
        fl = ", ".join(f"{k} {v:,}" for k, v in sorted(st.get("cells_dropped_flags", {}).items()))
        cols = ", ".join(st.get("cells_dropped_columns", []))
        lines.append(f"WARNING: per-cell evidence of {st['cells_dropped']:,} cells was not kept: no output column "
                     f"holds the value it was for (source column {cols})" + (f"; their flags: {fl}" if fl else "") +
                     ". Select that column unchanged (renaming it with `column AS alias` keeps it) to keep them.")
    if st.get("values_cut"):
        lines.append(f"WARNING: {st['rows_too_wide']:,} rows had more values than columns; "
                     f"{st['values_cut']:,} values past the last column were not kept.")
    if st.get("cells_shortened"):
        lines.append(f"{st['cells_shortened']:,} cells had more than 50 other values or a note over 500 characters; "
                     "those were shortened.")
    lines.append("Columns:")
    lines += [_summary_line(c, summaries.get(c, {})) for c in cols]
    if preview:
        shown = len(preview)
        lines.append(f"First {shown:,} rows:" if shown < info.n_rows else "All rows:")
        lines.append(" | ".join(cols))
        lines += [" | ".join(r) for r in preview]
    else:
        lines.append("No rows.")
    return "\n".join(lines)


_FRIENDLY = (
    ("not authorized", "Only reading is allowed here: {denied} is not."),
    ("authorization denied", "Only reading is allowed here: {denied} is not."),
    ("interrupted", ""),
    ("string or blob too big", f"A value grew past {MAX_VALUE_BYTES // (1024 * 1024)} MB; narrow the query."),
    ("too many attached", "ATTACH is not allowed here."),
    ("database is locked", "Another result of this chat is being saved right now, so this one could not be; nothing "
                           "was saved. Run the query again in a moment."),
    ("database or disk is full", "The disk is full, so the result could not be saved; nothing was saved."),
)


def _right_name(conn: sqlite3.Connection, query: str, failed: str) -> str:
    """After "no such column" or "no such function": the columns there are in what the query reads, or the functions closest to the one it
    named. Told only what was wrong, the AI guessed the next name, and each guess was another paid request."""
    if m := re.match(r"no such function: ([\w.]{1,60})", failed):
        near = difflib.get_close_matches(m.group(1).lower(), [n for sig, _what in _HELPERS for n in re.findall(r"\b([a-z]\w*)\(", sig)], n=3, cutoff=0.45)
        return f". Functions of this kind here: {', '.join(near)}" if near and not m.group(1).startswith("ws_") else ""
    m = re.match(r"no such column: ([\w.\" ]{1,80})", failed)
    if not m:
        return ""
    wanted, told = m.group(1).rpartition("."), []
    for name, alias in list(dict.fromkeys(re.findall(r"\b(?:from|join)\s+\"?([a-z_]\w*)\"?(?:\s+(?:as\s+)?([a-z_]\w*))?", filerows._bare(query), re.I)))[:6]:
        if wanted[0] and wanted[0].casefold() not in (name.casefold(), alias.casefold()):
            continue
        try:
            cols = [d[0] for d in conn.execute(f"SELECT * FROM {_qi(name)} LIMIT 0").description]
        except (sqlite3.Error, sqlite3.Warning):
            continue                                 # a name the query itself gives (WITH)
        told.append(f"{name} has {', '.join(cols[:40])}")
    return ". " + "; ".join(told) if told else ""


def _error_text(exc: BaseException, guard: _Guard, seconds: float) -> str:
    if guard.timed_out:
        return (f"The query ran longer than its time limit ({seconds:g} s) and was stopped; nothing was saved. "
                "Narrow it, filter earlier, or aggregate before joining.")
    if guard.stopped:
        return "The query was stopped; nothing was saved."
    if guard.function_error:
        return f"The query failed: {guard.function_error}."
    msg = str(exc).strip() or type(exc).__name__
    if isinstance(exc, sqlite3.ProgrammingError) and "one statement" in msg:
        return "Only one statement can be run at a time."
    for needle, text in _FRIENDLY:
        if needle in msg.lower() and text:
            return text.format(denied=guard.denied or "that")
    return f"The query failed: {msg[:500]}"


def run_sql(ws: Workspace, query: str, *, save_as: str = "", title: str = "", seconds: float = SQL_SECONDS,
            mask: Callable[[str], str] | None = None, ask: str = "", tz_min: int = 0,
            preview_rows: int = PREVIEW_ROWS, should_stop: Callable[[], bool] | None = None,
            max_rows: int = MAX_RESULT_ROWS, max_bytes: int = MAX_RESULT_BYTES) -> SqlResult:
    """Run one read-only query over the dataset and this chat's results and save its whole output as a result set
    (see the module notes). Never raises for the query's own faults: the SqlResult says what went wrong, in words
    the AI can act on. mask: applied to everything the AI is shown (the caller's ID-number masker)."""
    started = time.monotonic()
    seconds = max(0.1, min(float(seconds or SQL_SECONDS), MAX_SQL_SECONDS))
    hide = mask or (lambda s: s)
    why = _check_query(query) or _quoted_year(query) or _bare_src_union(query)
    if why:
        return SqlResult(ok=False, text=hide(why), error=hide(why))
    guard = _Guard(started + seconds, should_stop)
    # one of SQL_SLOTS places for a query in this process (SQLite's heap is shared by all of them)
    while not _SQL_SLOTS.acquire(timeout=0.25):
        if time.monotonic() > guard.deadline or (should_stop is not None and should_stop()):
            text = (f"{SQL_SLOTS} other queries were running on this server for the whole time limit, so this one "
                    "did not start; nothing was saved. Run it again in a moment.")
            return SqlResult(ok=False, text=text, error=text, seconds=time.monotonic() - started)
    try:
        return _run_sql(ws, query, guard, started, seconds, hide, save_as=save_as, title=title, mask=mask, ask=ask,
                        tz_min=tz_min, preview_rows=preview_rows, should_stop=should_stop, max_rows=max_rows,
                        max_bytes=max_bytes)
    finally:
        _SQL_SLOTS.release()


_AGGREGATE = re.compile(r"\b(?:count|sum|avg|total|group_concat|group\s+by)\b", re.I)
_COMPARED = re.compile(r"\s*(?:==?|!=|<>|<=|>=|<|>|(?:NOT\s+)?IN\s*\(|(?:NOT\s+)?BETWEEN)\s*'\s*\d{4}\s*'", re.I)


def _quoted_year(query: str) -> str:
    """Why a query is not run when it compares iso_year() with a year in quotes ('2024'): iso_year() gives a number,
    and SQLite never finds a number equal to a text, so the filter keeps no row and the result reads as "none
    in that year". "" otherwise."""
    hit = re.search(r"'\s*\d{4}\s*'\s*(?:==?|!=|<>|<=|>=|<|>)\s*iso_year\s*\(", query, re.I)
    for m in ([] if hit else re.finditer(r"\biso_year\s*\(", query, re.I)):
        depth, i = 1, m.end()
        while i < len(query) and depth:
            c = query[i]
            if c == "'":                       # a text in quotes, '' inside it included
                i += 1
                while i < len(query) and not (query[i] == "'" and query[i + 1:i + 2] != "'"):
                    i += 2 if query[i:i + 2] == "''" else 1
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            i += 1
        if not depth and _COMPARED.match(query, i):
            hit = m
            break
    if not hit:
        return ""
    return ("That query was not run: iso_year() gives a number (2024), and SQL never finds a number equal to the "
            "text '2024', so that filter would keep no row. Compare it with the number, without quotes: "
            "iso_year(x) = 2024.")


_AGG_CALL = re.compile(r"\b(?:count|sum|avg|min|max|total|group_concat|json_group_array|json_group_object|"
                       r"src_union)\s*\(", re.I)


def _top_level(text: str, start: int = 0):
    """(index, character) of each character of text outside quotes and brackets (depth 0), from start."""
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < len(text) and not (text[j] == c and text[j + 1:j + 2] != c):
                j += 2 if text[j:j + 2] == c * 2 else 1
            i = j + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0:
            yield i, c
        i += 1


def _bare_src_union(query: str) -> str:
    """Why a query is not run when it puts src_union() beside a plain column with no GROUP BY: src_union() is an
    aggregate, so the whole query becomes one row, its plain columns taken from one row SQLite picks (a total that
    names one customer, a "single" record). "" otherwise (only a plain SELECT is read; a WITH query is run)."""
    q = query.strip()
    if not re.match(r"select\b", q, re.I) or not re.search(r"\bsrc_union\s*\(", q, re.I) \
            or re.search(r"\bgroup\s+by\b", q, re.I):
        return ""
    start = re.match(r"select\s+(?:distinct\s+)?", q, re.I).end()
    end, items, last = None, [], start
    for i, c in _top_level(q, start):
        if c == "," :
            items.append(q[last:i])
            last = i + 1
        elif c in "Ff" and re.match(r"from\b", q[i:], re.I) and re.match(r"\s", q[i - 1]):
            end = i
            break
    if end is None:
        return ""
    items.append(q[last:end])
    plain = [x.strip() for x in items if x.strip() and not _AGG_CALL.search(x)
             and not re.fullmatch(r"(?:-?\d+(?:\.\d+)?|'(?:[^']|'')*')(?:\s+(?:AS\s+)?\w+)?", x.strip(), re.I)]
    if not plain:
        return ""
    return ("That query was not run: src_union() is an aggregate, so without GROUP BY it makes the whole query one "
            f"row, and {plain[0][:60]} would come from one row picked at random. Add GROUP BY the columns you show "
            "(one row per group, with the sources of its rows), or select _src for each row's own sources.")


_SHEET_VIEWS = re.compile(r"\bsheet_(?:records|rows|cells)\b", re.I)
_BY_FILE = re.compile(r"\b(?:file_id|file_name|file_date)\b", re.I)
_NUMBERS_USED = re.compile(r"\b(?:num|find_num|sum|avg|total|min|max)\s*\(|[<>]=?\s*-?\d", re.I)
_NOTE_CACHE: dict = {}
NOTE_SCAN_ROWS = 50_000             # rows read at most to tell a column's periods or a table's versions


_quoted_name = prompts.quoted       # a file, sheet or column name, or a cell, in one of the app's notes


class _Conn(sqlite3.Connection):
    """A query's connection, which knows its index file: its guard refuses the PRAGMA that names it."""
    index_path: str = ""


def _index_key(conn: sqlite3.Connection) -> tuple | None:
    """What the dataset's notes depend on: the index file and when it last changed (None when not known)."""
    try:
        path = getattr(conn, "index_path", "")
        if not path:
            path = next((p for _seq, db, p in conn.execute("PRAGMA database_list") if db == "ix" and p), None)
        if path:
            st = os.stat(path)
            return (str(path), st.st_mtime_ns, st.st_size)
    except (sqlite3.Error, OSError):
        return None
    return None


def _cached(conn: sqlite3.Connection, what: tuple, make: Callable[[], object]):
    key = _index_key(conn)
    if key is None:
        return make()
    full = (key, what)
    if full not in _NOTE_CACHE:
        if len(_NOTE_CACHE) > 64:
            _NOTE_CACHE.clear()
        _NOTE_CACHE[full] = make()
    return _NOTE_CACHE[full]


def _versions(conn: sqlite3.Connection) -> list[tuple[list, list[tuple[str, str]]]]:
    """Spreadsheet tables of one set of columns sent in several files where one record (the same first cell) is
    written with other values in another file (a tracker sent again with a new amount or status): (header, [(file
    name, newest email day)]) of each such set, at most three."""
    out = []
    try:
        groups = [h for (h,) in conn.execute(
            "SELECT header FROM ix.sheet_tables WHERE kind = 'table' AND header IS NOT NULL AND header <> '[]' "
            "GROUP BY header HAVING count(DISTINCT blob) > 1 ORDER BY count(DISTINCT blob) DESC LIMIT 20")]
        for header in groups:
            seen: dict = {}
            changed = False
            for blob, key, row_hash in conn.execute(
                    "SELECT r.blob, json_extract(r.cells, '$[0]'), r.row_hash FROM ix.sheet_rows r "
                    "JOIN ix.sheet_tables t ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg "
                    "WHERE t.header = ? AND t.kind = 'table' AND r.role = 'data' LIMIT ?", (header, NOTE_SCAN_ROWS)):
                k = " ".join(str(key or "").lower().split())
                if not k:
                    continue
                for other_blob, other_hash in seen.get(k, ()):
                    if other_blob != blob and other_hash != row_hash:
                        changed = True
                        break
                if changed:
                    break
                seen.setdefault(k, []).append((blob, row_hash))
            if not changed:
                continue
            files = conn.execute(
                "SELECT COALESCE(x.filename, ''), substr(min(i.date), 1, 10) AS d FROM ix.sheet_tables t "
                "LEFT JOIN ix.att_text x ON x.blob = t.blob LEFT JOIN mail.attachments a ON a.blob = t.blob "
                "LEFT JOIN mail.items i ON i.id = a.item_id WHERE t.header = ? GROUP BY t.blob ORDER BY d LIMIT 4",
                (header,)).fetchall()
            try:
                cols = [str(c) for c in json.loads(header) if c not in (None, "")]
            except ValueError:
                cols = []
            out.append((cols, [(str(f or ""), str(d or "")) for f, d in files]))
            if len(out) >= 3:
                break
    except sqlite3.Error:
        return []
    return out


def _versions_note(conn: sqlite3.Connection, query: str) -> str:
    """A note for a query over the spreadsheet rows of every file when some record is in two files with other
    values: sheet_records keeps a row once only when every cell is equal, so a changed record is there once per
    version, and a count, sum or list over all files takes it twice. "" otherwise."""
    where = re.search(r"\bwhere\b", query, re.I)
    if not _SHEET_VIEWS.search(query) or (where and _BY_FILE.search(query, where.end())):
        return ""                       # a query that already keeps to some files is not told again
    sets = _cached(conn, ("versions",), lambda: _versions(conn))
    if not sets:
        return ""
    cols, files = sets[0]
    shown = ", ".join(f"{_quoted_name(f)} of {d}" if d else _quoted_name(f) for f, d in files[:3])
    return (f"Spreadsheet tables with the same columns ({', '.join(_quoted_name(c) for c in cols[:6])}"
            + (", ..." if len(cols) > 6 else "") + f") come from several files ({shown}"
            + (" and more" if len(files) > 3 else "") + "), and some record is in two of them with other values "
            "(a newer amount, status or date). sheet_records keeps a row once only when every cell is equal, so a "
            "changed record is there once per file, and a count, sum or list over all of them takes it twice. To "
            "count each record once with its newest values, use collect, or keep for each "
            + (_quoted_name(cols[0]) if cols else "record") + " only its row from the newest file_date (row_hash "
            "differs between two versions of a record, so it cannot tell them apart); say which you did."
            + (f" {len(sets) - 1} more set(s) of tables are like this." if len(sets) > 1 else ""))


def _column_periods(conn: sqlite3.Connection, column: str) -> tuple[dict, dict]:
    """How the values of one spreadsheet column (by its name, in every table that has it) are written: {period:
    count} by values.per() and {currency: count} by values.currency(), values naming none left out."""
    periods: dict[str, int] = {}
    currencies: dict[str, int] = {}
    try:
        heads = [h for (h,) in conn.execute(
            "SELECT DISTINCT header FROM ix.sheet_tables WHERE kind = 'table' AND header IS NOT NULL LIMIT 5000")]
        for header in heads:
            k = values.header_index(header, column)
            if k is None:
                continue
            for (v,) in conn.execute(
                    "SELECT json_extract(r.cells, '$[' || ? || ']') FROM ix.sheet_rows r JOIN ix.sheet_tables t "
                    "ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg WHERE t.header = ? AND r.role = 'data' "
                    "LIMIT ?", (int(k), header, NOTE_SCAN_ROWS)):
                if v in (None, ""):
                    continue
                p, c = values.per(v), values.currency(v)
                if p:
                    periods[p] = periods.get(p, 0) + 1
                if c:
                    currencies[c] = currencies.get(c, 0) + 1
    except sqlite3.Error:
        return {}, {}
    return periods, currencies


def _periods_note(conn: sqlite3.Connection, query: str) -> str:
    """A note for a query that works with the numbers of a spreadsheet column (num(), a sum, a comparison) whose
    values are written per different periods ($90/hr and $120,000/yr) or in different currencies, when the query
    does not keep to one with per() or currency(). "" otherwise."""
    if not _NUMBERS_USED.search(query):
        return ""
    names = list(dict.fromkeys(m.replace("''", "'") for m in _CELL_NAME.findall(query)))[:6]
    said = []
    for name in names:
        periods, currencies = _cached(conn, ("periods", name.lower()), lambda n=name: _column_periods(conn, n))
        if len(periods) > 1 and not re.search(r"\bper\s*\(", query, re.I):
            said.append(f"{_quoted_name(name)} holds amounts per different periods ("
                        + ", ".join(f"{p} {n:,}" for p, n in sorted(periods.items(), key=lambda x: -x[1])) + ")")
        if len(currencies) > 1 and not re.search(r"\bcurrency\s*\(", query, re.I):
            said.append(f"{_quoted_name(name)} holds amounts in different currencies ("
                        + ", ".join(f"{c} {n:,}" for c, n in sorted(currencies.items(), key=lambda x: -x[1])) + ")")
    if not said:
        return ""
    return ("; ".join(said) + ": compare, sum or average them only within one per() and one currency() (for "
            "example WHERE per(cell(cells, header, 'Rate')) = 'hour'), and the user must know which ones are left out.")


def _unread_sheets(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """(file name, why) of each spreadsheet file the index could not read (none of its rows is in any view)."""
    try:
        return [(str(f or ""), str(why or "failed")) for f, why in conn.execute(
            "SELECT (SELECT a.filename FROM mail.attachments a WHERE a.blob = s.blob ORDER BY a.item_id LIMIT 1), "
            "s.status FROM ix.sheet_tabs s WHERE s.tab = ? AND s.status NOT IN ('ok', 'truncated') "
            "ORDER BY s.blob LIMIT 200", (indexdb.SHEET_FILE_TAB,))]
    except sqlite3.Error:
        return []


def _unread_note(conn: sqlite3.Connection, query: str) -> str:
    """A note for a query over the spreadsheet views when some spreadsheet file could not be read: its rows are
    in no view and in no result, and the answer says so, naming it. "" otherwise."""
    if not re.search(r"\bsheet_(?:records|rows|cells|tables)\b", query, re.I):
        return ""
    bad = _cached(conn, ("unread",), lambda: _unread_sheets(conn))
    if not bad:
        return ""
    shown = "; ".join(f"{_quoted_name(f)} ({why})" for f, why in bad[:5])
    return (f"{len(bad):,} spreadsheet file(s) could not be read, so their rows are in no sheet view and in no "
            f"result: the user must be told which ({shown}" + (f"; and {len(bad) - 5:,} more" if len(bad) > 5
                                                                    else "") + ").")


def _sheet_files(conn: sqlite3.Connection) -> list[tuple[str, list[str], bool]]:
    """(file name, its sheets with a table, whether it was read) of each spreadsheet file, at most 40."""
    try:
        rows = conn.execute(
            "SELECT s.blob, (SELECT a.filename FROM mail.attachments a WHERE a.blob = s.blob ORDER BY a.item_id "
            "LIMIT 1), group_concat(DISTINCT CASE WHEN s.tab >= 0 THEN s.name END), "
            "max(CASE WHEN s.tab = ? AND s.status NOT IN ('ok', 'truncated') THEN 1 ELSE 0 END) "
            "FROM ix.sheet_tabs s GROUP BY s.blob LIMIT 40", (indexdb.SHEET_FILE_TAB,)).fetchall()
    except sqlite3.Error:
        return []
    return sorted((str(f or ""), [x for x in str(tabs or "").split(",") if x], not bad) for _b, f, tabs, bad in rows)


def _empty_note(conn: sqlite3.Connection, query: str, info) -> str:
    """A note for a query over the spreadsheets that keeps no row (or only empty values) while it filters by a
    file or sheet named in quotes: the files and sheets there are, so a wrong name is not read as "no such
    records". "" otherwise."""
    if info is None or not re.search(r"\b(?:sheet_(?:records|rows|cells|tables)|file_records)\b", query, re.I) \
            or not re.search(r"\b(?:file_name|sheet)\s*(?:=|==|<>|!=|LIKE|IN|GLOB)\s*\(?\s*'", query, re.I):
        return ""
    stats = (info.stats or {}).get("columns") or {}
    empty = int(info.n_rows) == 0 or (int(info.n_rows) == 1 and stats
                                      and all(not (v or {}).get("filled") for v in stats.values()))
    if not empty:
        return ""
    files = _sheet_files(conn)
    if not files:
        return ""
    shown = "; ".join(_quoted_name(f) + (f" (sheets {', '.join(_quoted_name(t) for t in tabs[:6])})" if tabs
                                         else "") + ("" if ok else " (not read)") for f, tabs, ok in files[:12])
    return ("This query kept no row while it filters by a file or sheet name: the spreadsheet files and their "
            f"sheets are {shown}" + (f"; and {len(files) - 12} more" if len(files) > 12 else "")
            + ". Check those names before saying there are no such records.")


def _column_values(conn: sqlite3.Connection, column: str, most: int = 30) -> dict | None:
    """{value: rows} of one spreadsheet column (by its name, in every table that has it); None when it holds more
    than `most` different values (names, amounts, dates: not a set of states)."""
    seen: dict[str, int] = {}
    try:
        heads = [h for (h,) in conn.execute(
            "SELECT DISTINCT header FROM ix.sheet_tables WHERE kind = 'table' AND header IS NOT NULL LIMIT 5000")]
        for header in heads:
            k = values.header_index(header, column)
            if k is None:
                continue
            for (v,) in conn.execute(
                    "SELECT json_extract(r.cells, '$[' || ? || ']') FROM ix.sheet_rows r JOIN ix.sheet_tables t "
                    "ON t.blob = r.blob AND t.tab = r.tab AND t.seg = r.seg WHERE t.header = ? AND r.role = 'data' "
                    "LIMIT ?", (int(k), header, NOTE_SCAN_ROWS)):
                key = " ".join(str(v if v is not None else "").split())
                seen[key] = seen.get(key, 0) + 1
                if len(seen) > most:
                    return None
    except sqlite3.Error:
        return None
    return seen


def _filter_values_note(conn: sqlite3.Connection, query: str) -> str:
    """A note for a query that filters a spreadsheet column of a few states (Status: Paid, Open, Void ...) by
    text: every value the column holds, with how many rows, so a filter that keeps one more state (NOT IN
    ('paid') keeps Void too) can be seen. "" otherwise."""
    m = re.search(r"\bwhere\b", query, re.I)
    if not m or not re.search(r"'[^']*[A-Za-z][^']*'", query[m.end():]):
        return ""
    names = list(dict.fromkeys(x.replace("''", "'") for x in _CELL_NAME.findall(query[m.end():])))[:4]
    said = []
    for name in names:
        got = _cached(conn, ("values", name.lower()), lambda n=name: _column_values(conn, n))
        if not got or len(got) < 2:
            continue
        shown = ", ".join(f"{_quoted_name(v) if v else '(blank)'} {n:,}"
                          for v, n in sorted(got.items(), key=lambda x: (-x[1], x[0]))[:12])
        said.append(f"{_quoted_name(name)} holds {shown}")
    if not said:
        return ""
    return ("; ".join(said) + ": check that the filter keeps exactly the values the user means, and say which "
            "ones the answer leaves out.")


NOTES_SECONDS = 10.0
NOTES_CUT = ("The app's own checks of this result (copies of a file, periods, currencies, rows joined twice) did not end in time: ask "
             "for less in one query, or the user must be told that a total from it was not checked.")


def _checked(make: Callable[..., str], conn: sqlite3.Connection, *query: str) -> str:
    """A note on a query's result; one that cannot be made leaves the result as it is."""
    try:
        note = make(conn, *query)
    except Exception as e:  # noqa: BLE001
        log.info("sql note not made: %s", type(e).__name__)
        return ""
    return note + "." if note and not note.endswith(".") else note


def _sheet_notes(conn: sqlite3.Connection, query: str) -> list[str]:
    """The app's notes on a query over the spreadsheets (versions of a record, mixed periods, files not read)."""
    if docrows.VIEWS.search(query) and not re.search(r"\b(?:sheet_\w+|file_records)\b", query, re.I):
        return []                           # they speak of the spreadsheets' columns of that name
    out = []
    for make in (_versions_note, _periods_note, _filter_values_note, _unread_note):
        try:
            note = make(conn, query)
        except Exception as e:  # noqa: BLE001 - a note that cannot be made leaves the result as it is
            log.info("sql note not made: %s", type(e).__name__)
            note = ""
        if note:
            out.append(note)
    return out


def _repeat_warning(conn: sqlite3.Connection, query: str) -> str:
    """A line for a count or sum over sheet_rows when some data row is in two files (a file sent again): those
    rows are counted once per file; sheet_records holds each once. "" otherwise (or when it cannot be told)."""
    if re.search(r"\bsheet_cells\b", query, re.I) and re.search(r"\bsum\s*\(", query, re.I):
        return ("\nWARNING: a sum over sheet_cells adds a sheet's own total cells to the values they total, and every copy "
                "of a file that was sent again: it is too high. Read one file (read_file) and take the total it states, "
                "or sum one column over sheet_records.")
    counts, one_word = re.search(r"\bcount\s*\(", query, re.I), ""
    if counts and re.search(r"\bemails\b", query, re.I) and re.search(r"\b(?:subject|body)\b[^=<>]{0,12}\bLIKE\s*'%", query, re.I):
        one_word = ("\nWARNING: LIKE counts only the emails that write it this way. People say one thing in many words: see first how they say it "
                    "(search or list_emails with the question's own words), then count those.")
    if counts and re.search(r"\bsubject\b[^=<>]{0,12}\bLIKE\s*'%", query, re.I) and not \
            re.search(r"'(?:re|fwd?):", query, re.I):
        return ("\nWARNING: subject LIKE '%…%' counts replies and forwards of those emails too (Re:, Fw:), and our own: the count "
                "tool with the same words says how many of them are." + one_word)
    if one_word:
        return one_word
    halves = _column_twice(conn, query) if re.search(r"\b(?:sum|total|avg)\s*\(", query, re.I) else ""
    if halves:
        return halves
    if not (re.search(r"\bsheet_rows\b", query, re.I) and _AGGREGATE.search(query)):
        return ""
    try:
        if filerows.rows_of_one_file(conn, query):
            return ""
        hit = conn.execute(
            "SELECT 1 FROM ix.sheet_rows a JOIN ix.sheet_rows b ON b.row_hash = a.row_hash AND b.blob <> a.blob "
            "WHERE a.role = 'data' AND b.role = 'data' LIMIT 1").fetchone()
    except sqlite3.Error:
        return ""
    if not hit:
        return ""
    return ("\nWARNING: some spreadsheet rows are in more than one file (a file sent again, or a newer version of "
            "it): a count or sum over sheet_rows counts each once per file. Count records over sheet_records (each "
            "row once, from the newest file), or over file_records for one file, unless every copy is wanted.")


ADDED_NOTE = ("The end of the RESULT says which sheets' rows were added up. A column (Amount) means what its own sheet is about: if these "
              "are not the records the question asks for, that total is no answer. Take the values from the right emails or files "
              "(read and read_file open many at once) and add those up.")


def _rests_on(ws: "Workspace", conn: sqlite3.Connection, query: str, info: "ResultInfo", read: set[str]) -> str:
    """What the result rests on (evidence.py), from its rows' own sources, else from the rows the query reads: these are added to read."""
    if not info.n_rows:
        return ""
    try:
        refs = evidence.refs_of(ws.iter_rows(info.name)) if info.stats.get("rows_with_src") else evidence.refs_read(conn, query)
        read |= {":".join(r.split(":")[:2]) for r in refs}
        said = evidence.label(conn, refs, bool(re.search(r"\bcount\s*\(\s*(?!distinct\b)", filerows._bare(query), re.I)), "mail.")
    except (sqlite3.Error, WorkspaceError):
        return ""
    return "\n" + said if said else ""


def _copies_left_out(conn: sqlite3.Connection, query: str) -> str:
    """What a count or sum over the documents says of the copies it left out. "" when there were none."""
    if not documents.once(query):
        return ""
    try:
        return documents.left_out(conn, query, docrows._files(conn, query))
    except sqlite3.Error:
        return "\nA document emailed again unchanged (the same number, date and total) is counted once here."


def _added_up(conn: sqlite3.Connection, query: str) -> str:
    """The sheets whose rows a sum adds, each with a row of it: a total alone does not say what it is a total of (asked for
    one vendor's invoices, the AI added the Amount column of an incentive sheet, and said it was the invoices)."""
    flat = filerows.top_level(query)
    m = re.match(r"\s*select\b(?P<cols>.*?)\bfrom\b(?P<rest>.*?)(?=\b(?:group\s+by|having|order\s+by|limit|window)\b|;|\Z)", flat,
                 re.I | re.S)
    if not m or filerows._SET.search(flat) or not re.search(r"\b(?:sum|total|avg)\b", m.group("cols"), re.I) or \
            not re.search(r"\b(?:sheet_records|sheet_rows|file_records|pdf_records)\b", query[m.start("rest"):m.end("rest")], re.I):
        return ""
    try:
        pdf = re.search(r"\bpdf_records\b(?:\s+(?:as\s+)?(?!(?:where|join|left|inner|cross|on|group|order|limit|natural|using)\b)([a-z_]\w*))?",
                        query[m.start("rest"):m.end("rest")], re.I)
        at = f"{pdf.group(1) or 'pdf_records'}." if pdf else ""
        rows = conn.execute(f"SELECT {at}file_name, {at}{'page' if pdf else 'sheet'}, count(*), {at}cells, {at}header, sum(count(*)) OVER (), "
                            f"count(*) OVER () FROM {query[m.start('rest'):m.end('rest')]} GROUP BY {at}file_id, 2 ORDER BY 3 DESC, 1 LIMIT 6").fetchall()
        lines = []
        for file, tab, n, cells, header, _all, _sheets in rows:
            names, vals = json.loads(header or "[]"), json.loads(cells or "[]")
            row = "; ".join(f"{names[k] if k < len(names) and names[k] else f'Column {k + 1}'}: {str(v)[:40]}"
                            for k, v in enumerate(vals) if str(v or "").strip())
            lines.append(f"- {str(file or '')[:80]}, {'page' if pdf else 'sheet'} {str(tab or '')[:40]}: {n:,} row{'' if n == 1 else 's'}, such as {row[:360]}")
    except (sqlite3.Error, ValueError, TypeError):
        return ""                       # joined to another table, or written another way: said by nothing
    if not rows:
        return ""
    more = f"\n- and {rows[0][6] - len(rows):,} more sheets" if rows[0][6] > len(rows) else ""
    return f"\nWhat this adds up: {rows[0][5]:,} rows of {rows[0][6]:,} sheet{'' if rows[0][6] == 1 else 's'}:\n" + "\n".join(lines) + more


_AGG_OF = re.compile(r"\b(?:(sum|total|avg)|num)\s*\(", re.I)
_SAME_MONEY = {"$": "USD"}


def _inside(bare: str, at: int) -> int:
    """Where the bracket opened just before `at` closes."""
    depth = 1
    for i in range(at, len(bare)):
        depth += {"(": 1, ")": -1}.get(bare[i], 0)
        if not depth:
            return i
    return len(bare)


def _summed_note(conn: sqlite3.Connection, query: str) -> str:
    """What a sum or average of written amounts must say or not do, read off the very rows it adds: amounts in different currencies
    or per different periods in one total, rows with no amount in it, and a list of versions, where a corrected record stands twice.
    $450 and 800 euros of six invoices were "3050", without a word."""
    flat, bare = filerows.top_level(query), filerows._bare(query)
    if filerows._SET.search(flat):
        return ""
    starts = [m.start() for m in re.finditer(r"\bselect\b", flat, re.I)]
    m = re.match(r"select\b(?P<cols>.*?)\bfrom\b(?P<rest>.*?)(?=\b(?:group\s+by|having|order\s+by|limit|window)\b|;|\Z)",
                 flat[starts[-1]:] if starts else "", re.I | re.S)
    if not m:
        return ""
    at = starts[-1]
    before, rest = query[:at], query[at + m.start("rest"):at + m.end("rest")]
    said: list[str] = []
    seen: set[str] = set()
    for a in _AGG_OF.finditer(bare, at + m.start("cols"), at + m.end("cols")):
        lo, hi = a.end(), _inside(bare, a.end())
        adds = bool(a.group(1))
        if n := re.search(r"\bnum\s*\(", bare[lo:hi], re.I):
            lo += n.end()
            hi = _inside(bare, lo)
        x = re.sub(r"^\s*distinct\b", "", query[lo:hi], flags=re.I).strip()
        if not x or x.lower() in seen or len(seen) > 3:
            continue
        seen.add(x.lower())
        try:
            got = conn.execute(f"{before}SELECT currency({x}), per({x}), count(*), sum(num({x}) IS NULL), sum(num({x})) FROM {rest} "
                               "GROUP BY 1, 2 LIMIT 60").fetchall()
        except (sqlite3.Error, sqlite3.Warning):
            continue
        rows, none = sum(r[2] for r in got), sum(r[3] or 0 for r in got)
        if adds and not re.search(r"\b[cd]r\b", query, re.I):          # a ledger's credits and debits, both read as the amount written
            cr, dr = conn.execute(f"{before}SELECT coalesce(sum(rtrim({x}, ' .') LIKE '% cr'), 0), "
                                  f"coalesce(sum(rtrim({x}, ' .') LIKE '% dr'), 0) FROM {rest}").fetchone()
            if cr and dr:
                said.append(f"It adds {cr:,} amounts marked CR and {dr:,} marked DR as if they were alike: that is no total. Take one kind "
                            "off the other, or give a total for each")
        for k, helper, what in ((0, "currency", "in different currencies"), (1, "per", "per different periods")):
            by: dict[str, list] = {}
            for r in got:
                if r[k]:
                    b = by.setdefault(_SAME_MONEY.get(r[k], r[k]), [0, 0.0])
                    b[0], b[1] = b[0] + r[2], b[1] + (r[4] or 0)
            if k == 0 and not by:
                by = _money_beside(conn, before, x, rest)
            if len(by) > 1 and not adds and not re.search(rf"\b{helper}\b", bare, re.I):
                said.append(f"{x[:60]} holds amounts {what} ({', '.join(f'{c} {n:,}' for c, (n, _v) in by.items())}) and "
                            f"num() drops which is which: add {helper}({x[:60]}) as a column of its own")
            elif len(by) > 1 and not re.search(rf"\b{helper}\b", bare, re.I):
                said.append(f"It adds amounts {what} (" + ", ".join(f"{c}: {n:,} row{'' if n == 1 else 's'}, {v:,.2f}" for c, (n, v) in sorted(
                    by.items(), key=lambda b: -b[1][0])[:6]) + "): that is no total. Give one total for each, never one of both")
        if none and none < rows and adds:
            said.append(f"{none:,} of the {rows:,} rows it adds have no number there, so the total leaves them out: the user must know")
    for name in dict.fromkeys(re.findall(r"\b([a-z]\w*)_events\b", rest, re.I)):
        try:
            one, each = (conn.execute(f"SELECT count(*) FROM {_qi(t)}").fetchone()[0] for t in (name, f"{name}_events"))
        except (sqlite3.Error, sqlite3.Warning):
            continue
        if seen and each > one:
            said.append(f"{name}_events holds a record once for each version of it ({each:,} rows of {one:,} records), so a corrected one is "
                        f"added twice: for a total use {name}")
    return ". ".join(said) + "." if said else ""


def _of_select(query: str) -> tuple[str, str, str, str] | None:
    """The last top-level SELECT of a query in its parts: (what stands before it, its columns, its FROM and WHERE, the rest);
    None for one that cannot be told."""
    flat = filerows.top_level(query)
    starts = [m.start() for m in re.finditer(r"\bselect\b", flat, re.I)]
    if not starts or filerows._SET.search(flat):
        return None
    at = starts[-1]
    m = re.match(r"select\b(?P<cols>.*?)\bfrom\b(?P<rest>.*?)(?P<tail>\b(?:group\s+by|having|order\s+by|limit|window)\b.*|;.*|\Z)", flat[at:], re.I | re.S)
    if not m:
        return None
    return query[:at], *(query[at + m.start(k):at + m.end(k)] for k in ("cols", "rest", "tail"))


_PERIOD_WORD = re.compile(
    r"(?<![A-Za-z])(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![A-Za-z])"
    r"(?:['\u2019 _-]{0,2}(?:20)?(\d\d)(?!\d))?|(?<![A-Za-z0-9])(?:q([1-4])|(?:week|wk|w)[ _-]?(\d{1,2}))(?![A-Za-z0-9])|(?<!\d)((?:19|20)\d\d)(?!\d)|(?<![\dvV.])(\d{1,2})[-._/](\d{1,2})(?:[-._/](\d{2,4}))?(?!\d)", re.I)


def _period_named(*texts) -> str:
    """The period a file's, a sheet's or a table's name gives, in one form ("" when none does): April's payroll and May's are of two,
    a list sent again under its own name is of none."""
    found = set()
    for text in texts:
        for word, short, quarter, week, year, a, b, c in _PERIOD_WORD.findall(str(text or "")):
            found |= {f"20{short}"} if short else set()
            found.add(word[:3].lower() if word else f"q{quarter}" if quarter else f"w{int(week)}" if week else year or f"{int(a)}.{int(b)}.{c[-2:]}")
    return " ".join(sorted(found))


def _other_periods(conn: sqlite3.Connection) -> list[str]:
    """Two files, named for different periods, that hold an equal row (with the same columns): [] when there are none."""
    named = {}
    for blob, name, tabs in conn.execute("SELECT b.blob, x.filename, group_concat(b.name, ' ; ') FROM ix.sheet_tabs b LEFT JOIN ix.att_text x "
                                         "ON x.blob = b.blob GROUP BY b.blob"):
        if p := _period_named(name, tabs):
            named[blob] = (p, str(name or ""))
    if len({p for p, _n in named.values()}) < 2:
        return []
    for (blobs,) in conn.execute("SELECT group_concat(DISTINCT r.blob) FROM ix.sheet_rows r JOIN ix.sheet_tables t ON t.blob = r.blob AND t.tab = r.tab "
                                 "AND t.seg = r.seg WHERE r.role = 'data' AND t.kind = 'table' GROUP BY r.row_hash, t.header HAVING count(DISTINCT r.blob) > 1"):
        of = {}
        for b in blobs.split(","):
            if b in named:
                of.setdefault(*named[b])
        if len(of) > 1:
            return list(of.values())[:2]
    return []


def _each_period_note(conn: sqlite3.Connection, query: str, ran: str) -> str:
    """For a query over rows that also stand, equal, in a file of another period: what it gives when each period's row counts. A row is
    kept once among files, right for a list sent again and wrong for what was paid each month (April's 18,000 and the same 18,000 of
    May were one, without a word)."""
    if not re.search(r"\bsheet_records\b", query, re.I) or not (files := _cached(conn, ("periods apart",), lambda: _other_periods(conn))):
        return ""
    apart, _ = filerows.read_whole(conn, query, each_period=True)
    if apart == ran or "ws_period" not in apart:
        return ""

    def give(q: str) -> tuple[list[str], list[tuple]]:
        cur = conn.execute(q)
        keep = [i for i, d in enumerate(cur.description) if d[0].lower() not in RESERVED_COLUMNS]
        return [cur.description[i][0] for i in keep], [tuple(r[i] for i in keep) for r in cur.fetchmany(5000)]
    cols, one = give(ran)
    _, each = give(apart)
    if one == each:
        return ""
    numbers = (int, float)

    def n(v) -> str:
        return f"{round(v, 2):,}"
    if len(one) == len(each) == 1:
        other = [f"{_quoted_name(c)} {n(b)} (here {n(a)})" for c, a, b in zip(cols, one[0], each[0])
                 if isinstance(b, numbers) and isinstance(a, numbers) and a != b]
        if not other:
            return ""
        said = "With each period's row counted: " + ", ".join(other[:4])
    elif len(one) == len(each):
        changed = [(a, b) for a, b in zip(one, each) if a != b]
        said = f"{len(changed):,} of its {len(one):,} rows give other numbers when each period's row counts"
        at = next(((a, b, k) for a, b in changed for k in range(len(cols)) if a[k] != b[k] and isinstance(b[k], numbers) and isinstance(a[k], numbers)
                   and all(a[j] == b[j] for j in range(k))), None)
        if at:
            a, b, k = at
            said += f" ({_quoted_name(cols[k])} of {_quoted_name(a[0])}: {n(b[k])}, here {n(a[k])})"
    else:
        said = f"With each period's row kept: {len(each):,}{'+' if len(each) == 5000 else ''} rows (here {len(one):,}{'+' if len(one) == 5000 else ''})"
    return (f"Equal rows stand in files of different periods ({', '.join(_quoted_name(f, 80) for f in files)}) and sheet_records keeps such a row once. "
            f"{said}. Right for money, hours or events of each period: the numbers with each period's row (file_records holds every "
            "file's rows). Right for people or things on a list that is sent again: once. Where the two differ, the user is told which this is")


def _text_math_note(conn: sqlite3.Connection, query: str) -> str:
    """Amounts written as text and added, compared or put in order as they are: SQLite adds "$1,200" as 0 and puts "$900" above "$1,200"."""
    parts = _of_select(query)
    if parts is None:
        return ""
    before, cols, rest, tail = parts
    bare = filerows._bare(cols)
    asked: list[tuple[str, str]] = []
    for m in re.finditer(r"\b(sum|total|avg|min|max)\s*\(", bare, re.I):
        asked.append((m.group(1).lower(), re.sub(r"^\s*distinct\b", "", cols[m.end():_inside(bare, m.end())], flags=re.I).strip()))
    order = re.search(r"\border\s+by\b(.*?)(?=\blimit\b|;|\Z)", filerows.top_level(tail), re.I | re.S)
    if order and not re.search(r"\bgroup\s+by\b", tail, re.I):
        lo, hi = order.span(1)
        first = _first_item(filerows._bare(tail)[lo:hi])
        x = re.sub(r"\s+(?:asc|desc)\b.*$|\s+nulls\s+(?:first|last)\s*$", "", tail[lo:lo + first], flags=re.I | re.S).strip()
        named = re.search(rf"(?:^|,)([^,]*(?:\([^()]*(?:\([^()]*\)[^()]*)*\)[^,]*)?)\bas\s+{re.escape(x)}\s*(?=,|$)", cols, re.I) if re.fullmatch(r"[A-Za-z_]\w*", x) else None
        asked.append(("order by", named.group(1).strip() if named else x))
    said = []
    for how, x in list(dict.fromkeys(asked))[:6]:
        if not x or re.fullmatch(r"[\d\s*.]+", x) or re.search(r"\b(?:num|find_num|percent|iso_\w+|days_between|length|count|round|cast|date|julianday)\s*\(", x, re.I):
            continue
        try:
            filled, wrong, days, one = conn.execute(
                f"{before}SELECT count(v), sum(typeof(v) = 'text' AND num(v) IS NOT NULL AND (CAST(v AS REAL) <> num(v) OR ?1)), "
                f"sum(typeof(v) = 'text' AND iso_date(v) IS NOT NULL AND v NOT GLOB '[12][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]*'), min(v) FROM "
                f"(SELECT nullif(trim({x}), '') AS v, typeof({x}) AS t FROM {rest}) WHERE t = 'text'", (how in ("min", "max", "order by"),)).fetchone()
        except (sqlite3.Error, sqlite3.Warning):
            continue
        if not filled:
            continue
        shown = x if len(x) <= 80 else x[:79] + "…"
        if days and days * 2 > filled:
            if how in ("min", "max", "order by"):
                said.append(f"{shown} holds days written as text, and {how.upper()} compares them letter by letter: use iso_date({shown})")
        elif wrong and wrong * 2 > filled or wrong and how in ("sum", "total", "avg"):
            said.append(f"{shown} holds amounts written as text: " + (
                f"{how.upper()} compares them letter by letter ('$900' comes after '$1,200')" if how in ("min", "max", "order by") else
                f"{how.upper()} takes such a text as 0 or as its first digits") + f". This result is wrong: use num({shown})")
    return ". ".join(dict.fromkeys(said))


def _first_item(bare: str) -> int:
    """Where the first of a list of expressions ends (its comma, or the end)."""
    depth = 0
    for i, c in enumerate(bare):
        depth += {"(": 1, ")": -1}.get(c, 0)
        if c == "," and depth == 0:
            return i
    return len(bare)


_FROM_TABLE = re.compile(r"(?:^|\bjoin\b|,)\s*([A-Za-z_]\w*)(?:\s+(?:as\s+)?(?!(?:where|join|left|right|inner|cross|full|natural|on|using|as)\b)([A-Za-z_]\w*))?", re.I)


_DAY_ASKED = re.compile(r"(?:\b(?:not\s+)?(?:like|glob|between|in\s*\()|==?|!=|<>|<=|>=|<|>)\s*'(?:19|20)\d\d(?:-\d\d){0,2}-?[%*]?'", re.I)
_DAY_PART = re.compile(r"\s*(?:(?:substr|substring)\s*\((?P<a>.*),\s*1\s*,\s*\d+\s*\)|strftime\s*\(\s*'[^']*'\s*,(?P<b>.*)\)|(?:date|datetime)\s*\((?P<c>[^,]*(?:\(.*\))?)\))\s*", re.I | re.S)


def _day_filter_note(conn: sqlite3.Connection, query: str) -> str:
    """Days compared as they are written, in a column that writes them in more than one way: LIKE '2025-03%' keeps 2025-03-01 and drops 03/09/2025.
    The query is asked again with each such day read as a day, and only a result that then differs is spoken of: of 11 starts of two months 3 were given."""
    bare, wrap = filerows._bare(query), {}
    for m in _DAY_ASKED.finditer(query):
        if bare[m.start()] == "\x01":
            continue                                   # inside a text in quotes
        hi = len(bare[:m.start()].rstrip())
        lo = hi
        if bare[hi - 1:hi] == ")":
            depth = 0
            while lo > 0:
                lo -= 1
                depth += {")": 1, "(": -1}.get(bare[lo], 0)
                if not depth:
                    break
        elif bare[hi - 1:hi] == '"':
            lo = bare.rfind('"', 0, hi - 1)
        while lo > 0 and re.match(r'[\w."]', bare[lo - 1]):       # the function's name, or the column's with its table
            lo -= 1
        x = query[lo:hi]
        if part := _DAY_PART.fullmatch(x):
            k = next(k for k in "abc" if part[k])
            lo, hi, x = lo + part.start(k), lo + part.end(k), part[k]
        if re.search(r"[A-Za-z_]", x) and not re.search(r"\b(?:iso_\w+|email_day|excel_date|strftime|date|datetime)\s*\(", x, re.I):
            wrap[lo, hi] = x.strip()
    if not wrap:
        return ""
    read = query
    for (lo, hi), x in sorted(wrap.items(), reverse=True):
        read = f"{read[:lo]} (CASE WHEN {x} GLOB '[12][0-9][0-9][0-9]-[01][0-9]*' THEN {x} ELSE coalesce(iso_date({x}), {x}) END) {read[hi:]}"
    a, b = (re.sub(r"[;\s]+\Z", "", q) + "\n" for q in (read, query))
    rows, had, other, gone = conn.execute(
        f"WITH a_ AS MATERIALIZED (SELECT * FROM ({a})), b_ AS MATERIALIZED (SELECT * FROM ({b})) SELECT (SELECT count(*) FROM a_), (SELECT count(*) FROM b_), "
        "(SELECT count(*) FROM (SELECT * FROM a_ EXCEPT SELECT * FROM b_)), (SELECT count(*) FROM (SELECT * FROM b_ EXCEPT SELECT * FROM a_))").fetchone()
    if not other and not gone:
        return ""
    of = " and ".join(dict.fromkeys(x if len(x) <= 80 else x[:79] + "…" for x in wrap.values()))
    return (f"{of} holds days written in other ways too (such as 3/9/2025), and the filter compares them letter by letter. With each read as a day this query gives "
            + (f"{rows:,} rows, here {had:,}" if rows != had else "other values than here") + ". This result is wrong: compare iso_date(x) in place of x")


def _with_sources(conn: sqlite3.Connection, query: str) -> str:
    """The query with its rows' evidence kept where it was forgotten and can be: a list of rows, or groups of a spreadsheet's rows. Without it a row has no
    email to open, and nothing is said of the newer emails about its list: 11 of 26 real queries had left it out. Any other query as it is."""
    parts = _of_select(query)
    if parts is None or re.search(r"\b_src\b", query, re.I):
        return query
    before, cols, rest, tail = parts
    flat, named = filerows.top_level(cols), filerows.top_level(rest)
    grouped = bool(re.match(r"\s*group\s+by\b", filerows.top_level(tail), re.I))
    if re.match(r"\s*distinct\b", flat, re.I):
        return query
    for m in () if grouped else _AGG_CALL.finditer(flat):
        end = _inside(flat, m.end())
        if not re.match(r"\)\s*(?:filter\b.*?\)\s*)?over\b", flat[end:], re.I | re.S) and not (m.group(0)[:3].lower() in ("min", "max") and _first_item(flat[m.end():end]) < end - m.end()):
            return query                           # one row of many: a total
    while (inner := re.sub(r"\([^()]*\)", lambda m: "\x01" * len(m.group(0)), named)) != named:
        named = inner
    of = [(m.group(1).lower(), m.group(2) or m.group(1)) for m in _FROM_TABLE.finditer(re.split(r"\bwhere\b", named, maxsplit=1, flags=re.I)[0])]
    kept = []
    for view, name in of[:4]:
        if grouped and view not in evidence._LINES:
            continue                               # the sources of a group of a million emails cost more than its count
        try:
            conn.execute(f"{before}SELECT {name}._src FROM {rest}\n LIMIT 0")
            kept.append(f"{f'src_union({name}._src)' if grouped else f'{name}._src'} AS _src")
        except (sqlite3.Error, sqlite3.Warning):
            continue                               # a table with no evidence of its own
    if not kept:
        return query
    whole = f"{before}SELECT {cols.rstrip()}, {', '.join(kept)}\nFROM {rest}{tail}"
    try:
        had, has = (conn.execute("SELECT * FROM (" + re.sub(r"[;\s]+\Z", "", q) + "\n) LIMIT 0").description for q in (query, whole))
    except (sqlite3.Error, sqlite3.Warning):
        return query
    names = [c[0].lower() for c in had]
    return query if _provenance(names)[2] or len(has) != len(had) + len(kept) else whole


def _twice_joined_note(conn: sqlite3.Connection, query: str) -> str:
    """A sum over joined tables whose rows the join repeats: one invoice joined to three emails of its sender was added three times."""
    parts = _of_select(query)
    if parts is None:
        return ""
    before, cols, rest, _tail = parts
    bare, flat = filerows._bare(cols), filerows.top_level(rest)
    while (inner := re.sub(r"\([^()]*\)", lambda m: "\x01" * len(m.group(0)), flat)) != flat:
        flat = inner                        # commas inside brackets part no tables
    of = [(m.group(1), m.group(2) or m.group(1)) for m in _FROM_TABLE.finditer(re.split(r"\bwhere\b", flat, maxsplit=1, flags=re.I)[0])]
    if len(of) < 2:
        return ""
    for m in re.finditer(r"\b(?:sum|total|avg)\s*\(", bare, re.I):
        x = cols[m.end():_inside(bare, m.end())]
        if re.match(r"\s*distinct\b", x, re.I) or not re.search(r"[A-Za-z_]", x):
            continue
        owners = [a for _t, a in of if re.search(rf"\b{re.escape(a)}\s*\.", x, re.I)]
        if not owners:
            for _t, a in of:
                try:                    # an unqualified column: the one table that has it
                    conn.execute(f"{before}SELECT {re.sub(r'(?<![.\w])(cells|header|[A-Za-z_]\w*)(?=\s*[,)]|\s*$)', lambda c, a=a: f'{a}.{c.group(1)}', x)} FROM {rest} LIMIT 0")
                    owners.append(a)
                except (sqlite3.Error, sqlite3.Warning):
                    pass
        if len(owners) != 1:
            continue
        a = owners[0]
        for key in ("_row", "_src"):
            try:
                rows, own, used = conn.execute(f"{before}SELECT count(*), count(DISTINCT {a}.{key}), count({a}.{key}) FROM {rest}").fetchone()
            except (sqlite3.Error, sqlite3.Warning):
                continue
            if own and used > own:
                return (f"The join repeats rows of {a}: {own:,} rows of it became {used:,}, and the sum adds each amount as many times as its row "
                        f"matched. This total is wrong unless that is meant: add up {a} alone, or join it to a list that has each key once "
                        "(SELECT DISTINCT)")
            break
    return ""


def _names_put_together_note(conn: sqlite3.Connection, query: str) -> str:
    """Rows grouped by name_key whose names are written with different initials: "Ravi A. Kumar" and "Ravi B. Kumar" were one total."""
    m = re.search(r"\b(?:group|partition)\s+by\b", query, re.I)
    parts = _of_select(query)
    if not m or parts is None:
        return ""
    before, _cols, rest, _tail = parts
    bare = filerows._bare(query)
    for g in re.finditer(r"\bname_key\s*\(", bare[m.end():], re.I):
        lo = m.end() + g.end()
        x = query[lo:_inside(bare, lo)].strip()
        if re.fullmatch(r"[A-Za-z_]\w*", x):               # an alias of the columns
            named = re.search(rf"((?:cell\s*\([^()]*\))|[\w.]+)\s+as\s+{re.escape(x)}\b", query, re.I)
            x = named.group(1) if named else x
        found = []
        try:
            for (written,) in conn.execute(f"{before}SELECT group_concat(v, char(31)) FROM (SELECT DISTINCT trim({x}) AS v, name_key({x}) AS k FROM {rest}) "
                                           "GROUP BY k HAVING count(DISTINCT norm(v)) > 1 LIMIT 500"):
                marks: dict[frozenset, str] = {}
                for n in str(written or "").split("\x1f"):
                    if own := frozenset(c.lower() for c in re.findall(r"(?<!\w)([^\W\d_])(?!\w)", n)):
                        marks.setdefault(own, n)
                if len(marks) > 1:
                    found.append(" and ".join(_quoted_name(n, 40) for n in list(marks.values())[:3]))
        except (sqlite3.Error, sqlite3.Warning):
            continue
        if found:
            return (f"name_key puts together names written with different initials ({'; '.join(found[:4])}{'; and more' if len(found) > 4 else ''}): they may "
                    "be different people. Compare what else their rows say (an address, a company); to keep them apart group by norm(name)")
    return ""


def _money_beside(conn: sqlite3.Connection, before: str, x: str, rest: str) -> dict[str, list]:
    """The currencies written in a column of their own beside the amounts a sum adds: {currency: [rows, sum]}."""
    try:
        names = [d[0] for d in conn.execute(f"{before}SELECT * FROM {rest} LIMIT 0").description]
    except (sqlite3.Error, sqlite3.Warning):
        return {}
    own = next((n for n in names if re.fullmatch(r"(?i)(?:.*[ _])?(?:currency|ccy)", n)), None)
    col = _qi(own) if own else "cell(cells, header, 'Currency')" if {"cells", "header"} <= set(names) else None
    if col is None:
        return {}
    out: dict[str, list] = {}

    def called(c: str) -> str:
        c = _SAME_MONEY.get(c, c)
        return c if re.fullmatch(r"[A-Z]{3}|[^\w\s]", c) else _quoted_name(c, 24)      # a cell's own words, whoever wrote them
    try:
        for c, n, v in conn.execute(f"{before}SELECT upper(trim({col})), count(num({x})), sum(num({x})) FROM {rest} GROUP BY 1 LIMIT 40"):
            if c and n:
                b = out.setdefault(called(c), [0, 0.0])
                b[0], b[1] = b[0] + n, b[1] + (v or 0)
    except (sqlite3.Error, sqlite3.Warning):
        return {}
    return out


_FILE_IS = re.compile(r"(\bfile_id\s*(?:==?|!=|<>)\s*)'?@?(\d{1,9})'?(?![\w.'])", re.I)
# each number ends with a comma or the bracket: with the comma optional, a long list that ends otherwise was tried for ever
_FILE_IN = re.compile(r"(\bfile_id\s+(?:NOT\s+)?IN\s*\()((?:\s*'?@?\d{1,9}'?\s*(?:,|(?=\))))+)(\))", re.I)


def _file_numbers(ws: Workspace, query: str) -> str:
    """The query with a file's number as every RESULT writes it (@15684) put as the id the views have: "file_id = 15684" kept
    no row, and the AI asked four more times. A number that is no attachment's stays."""
    if not (_FILE_IS.search(query) or _FILE_IN.search(query)):
        return query

    numbers = {n for m in _FILE_IS.finditer(query) for n in [m.group(2)]}
    numbers |= {n for m in _FILE_IN.finditer(query) for n in re.findall(r"\d+", m.group(2))}
    try:
        with contextlib.closing(sqlite3.connect(indexdb.ro_uri(ws.session_dir / "mail.db"), uri=True)) as mail:
            ids = {str(i): "'" + str(b).replace("'", "''") + "'" for i, b in mail.execute(
                "SELECT id, blob FROM attachments WHERE id IN (SELECT value FROM json_each(?)) AND blob <> ''",
                (json.dumps([int(n) for n in numbers]),))}
    except sqlite3.Error:
        return query

    def one(m: re.Match) -> str:
        return ids.get(m.group("n"), m.group(0))

    literal = re.compile(r"'?@?(?P<n>\d{1,9})'?")
    query = _FILE_IS.sub(lambda m: m.group(1) + literal.sub(one, m.group(0)[len(m.group(1)):]), query)
    return _FILE_IN.sub(lambda m: m.group(1) + literal.sub(one, m.group(2)) + m.group(3), query)


_FILE_NAMED = re.compile(r"\bfile_name\s*(=|\bLIKE\b)\s*'((?:[^']|'')+)'", re.I)
_CELL_NAME = re.compile(r"\bcell\s*\(\s*[^,()]+,\s*[^,()]+,\s*'((?:[^']|'')+)'\s*\)", re.I)


def _column_twice(conn: sqlite3.Connection, query: str) -> str:
    """A line for a sum over cell(cells, header, 'Hours') when a sheet of the files asked about has that column twice (days
    1-15 and 16-31 printed side by side, each with its own total row): the sum was half the month, or twice it."""
    names = {re.sub(r"[\W_]+", "", m.group(1).casefold()): m.group(1) for m in _CELL_NAME.finditer(query)}
    files = re.findall(r"'([0-9a-f]{40,64})'", query)
    held: dict[tuple, int] = {}
    try:
        for m in _FILE_NAMED.finditer(query) if names else ():      # files picked by their name
            files += [r[0] for r in conn.execute(f"SELECT blob FROM ix.att_text WHERE filename {m.group(1)} ? LIMIT 200",
                                                 (m.group(2).replace("''", "'"),))]
        if not names or not files:          # over all files a few such sheets say nothing about this sum
            return ""
        for blob, tab, header in conn.execute("SELECT blob, tab, header FROM ix.sheet_tables WHERE blob IN "
                                              "(SELECT value FROM json_each(?))", (json.dumps(files),)):
            for h in json.loads(header or "[]"):
                h = re.sub(r"[\W_]+", "", str(h or "").casefold())
                if h in names:
                    held[blob, tab, h] = held.get((blob, tab, h), 0) + 1
    except (sqlite3.Error, ValueError):
        return ""
    twice = next((names[h] for (_b, _t, h), n in held.items() if n > 1), "")
    return (f"\nWARNING: one sheet of these files has the column '{twice}' more than once (one table printed in parts next "
            "to each other, often with a total row under each): this sum can leave parts out or add totals to what they "
            "total. Read one of the files (read_file) and take the total it states for all of it.") if twice else ""


def _column_elsewhere(conn: sqlite3.Connection, query: str, names: list[str]) -> str:
    """A line for a column that some of the tables a query reads do not have: their rows are empty there, so a list has blanks and a
    total leaves them out, while the sheet of one month may only call "Amount" its "Total due". Which files, and what their columns are."""
    parts = _of_select(query)
    if not parts or not re.search(r"\b(?:sheet_records|pdf_records|file_records)\b", parts[2], re.I):
        return ""
    try:
        read = conn.execute(f"{parts[0]}SELECT header, min(file_name), count(*) FROM {parts[2]} GROUP BY header LIMIT 400").fetchall()
    except (sqlite3.Error, sqlite3.Warning):
        return ""                                   # joined, or its own columns: said by nothing
    said = []
    for n in names[:4]:
        has = {h: {x for x in names if values.header_index(h, x) is not None} for h, _f, _c in read if h}
        # a query that gives their own name for it too (coalesce, CASE, a second column), one the others do not have, has seen to it
        both = {x for h in has if n in has[h] for x in has[h]}
        without = [(h, f, c) for h, f, c in read if h and n not in has[h] and not has[h] - both]
        if without and both:
            rows = sum(c for _h, _f, c in without)
            which = []
            for h, f, c in sorted(without, key=lambda w: -w[2])[:4]:
                try:
                    cols = [str(x)[:40] for x in json.loads(h) if str(x or "").strip()][:14]
                except (ValueError, TypeError):
                    cols = []
                which.append(f'"{str(f or "")[:80]}" ({c:,} row{"" if c == 1 else "s"}; its columns: {", ".join(cols)})')
            said.append(f"{rows:,} of the {sum(r[2] for r in read):,} rows read come from tables without a column {n!r}, so it is empty for them: "
                        + "; ".join(which) + (f"; and {len(without) - 4} more" if len(without) > 4 else ""))
    return ("\n" + ". ".join(said) + ". Where one of those columns means the same, read it too: coalesce(cell(cells, header, 'one'), cell(cells, "
            "header, 'other')).") if said else ""


def _column_hint(conn: sqlite3.Connection, query: str) -> str:
    """A line for cell(cells, header, 'Name') naming a column that no spreadsheet table has (cell() is then
    empty on every row, and the result looks like "no such rows"): the closest real column names. "" otherwise."""
    names = list(dict.fromkeys(m.replace("''", "'") for m in _CELL_NAME.findall(query)))[:20]
    if not names:
        return ""
    try:
        headers = [str(h) for (h,) in conn.execute(
            "SELECT DISTINCT header FROM ix.sheet_tables WHERE header IS NOT NULL LIMIT 5000")]
    except sqlite3.Error:
        return ""
    if re.search(r"\bpdf_(?:records|tables)\b", query, re.I):           # cell() reads the tables of PDFs too
        try:
            headers = [str(h) for (h,) in conn.execute("SELECT DISTINCT header FROM pdf_records WHERE header IS NOT NULL LIMIT 5000")] + (
                headers if re.search(r"\bsheet_", query, re.I) else [])
        except sqlite3.Error:
            return ""
    if not headers:
        return ""
    missing = [n for n in names if not any(values.header_index(h, n) is not None for h in headers)]
    if not missing:
        return _column_elsewhere(conn, query, names)
    cols: dict[str, int] = {}
    for h in headers:
        try:
            got = json.loads(h)
        except ValueError:
            continue
        for c in set(str(x) for x in got if x not in (None, "")) if isinstance(got, list) else ():
            cols[c] = cols.get(c, 0) + 1
    by_loose: dict[str, str] = {}
    for c in sorted(cols, key=lambda c: -cols[c]):
        by_loose.setdefault(textutil.loose(c), c)
    parts = []
    for n in missing[:8]:
        close = [by_loose[k] for k in difflib.get_close_matches(textutil.loose(n), list(by_loose), n=4, cutoff=0.5)]
        words = [w for w in re.findall(r"[^\W_]+", n.lower()) if len(w) > 2]
        near = [c for c in sorted(cols, key=lambda c: -cols[c]) if any(w in c.lower() for w in words)][:4]
        sugg = list(dict.fromkeys(close + near))[:6]
        parts.append(f"'{n}'" + (f" (closest column names: {', '.join(repr(x) for x in sugg)})" if sugg else ""))
    common = sorted(cols, key=lambda c: (-cols[c], c))[:30]
    return (f"\nNo {'' if re.search(r'pdf_', query, re.I) else 'spreadsheet '}table has a column named " + "; ".join(parts) + ": cell() is empty for it on every "
            "row. Use the tables' own column names (sql over sheet_tables lists every header). The most common: "
            + ", ".join(repr(c) for c in common) + ".")


def _run_sql(ws: Workspace, query: str, guard: _Guard, started: float, seconds: float, hide, *, save_as: str,
             title: str, mask, ask: str, tz_min: int, preview_rows: int, should_stop, max_rows: int,
             max_bytes: int) -> SqlResult:
    try:
        conn, _views = open_query_connection(ws, guard, tz_min, query)
    except (sqlite3.Error, OSError) as exc:
        log.warning("workspace %s: query connection not opened (%s)", ws.chat_id[:6], type(exc).__name__)
        text = "The data could not be opened for reading right now."
        return SqlResult(ok=False, text=text, error=text)
    writer: ResultWriter | None = None
    busy_set = False
    clock = values.RegexClock(guard.deadline, should_stop)       # a hard limit on regexp() & co. (see values.py)
    try:
        clock.__enter__()
        try:
            query = written = _file_numbers(ws, query)
            try:
                query, whole = filerows.read_whole(conn, query)
            except sqlite3.Error:           # an index without sheets
                whole = ""
            query = _with_sources(conn, query)
            cur = conn.execute(query)
        except (sqlite3.Error, sqlite3.Warning) as exc:
            text = hide(_error_text(exc, guard, seconds) + _right_name(conn, query, str(exc)))
            return SqlResult(ok=False, text=text, error=text, seconds=time.monotonic() - started)
        raw_cols = [d[0] for d in (cur.description or [])]
        if not raw_cols:
            text = "The statement returns no columns."
            return SqlResult(ok=False, text=text, error=text)
        src_idx, make_src, prov = _provenance(raw_cols)
        cells_idx = [i for i, c in enumerate(raw_cols) if c.lower() == "_cells"]
        keep = [i for i, c in enumerate(raw_cols) if c.lower() not in RESERVED_COLUMNS]
        if not keep:
            text = "The query returns only reserved columns (_row, _src, _cells): select at least one other column."
            return SqlResult(ok=False, text=text, error=text)
        out_cols = unique_columns(_ids_named([raw_cols[i] for i in keep], query))
        cell_map = _CellMap(raw_cols, keep, out_cols, cells_idx, query) if cells_idx else None
        parents = _parents(ws, guard)
        # waiting for another writer of this chat counts against the query's own time limit (not BUSY_MS)
        ws.conn.execute(f"PRAGMA busy_timeout={int(max(0.05, guard.deadline - time.monotonic()) * 1000)}")
        busy_set = True
        try:
            # the whole query (at most MAX_SQL_CHARS): the calculation log will reuse it as it was run
            writer = ws.create(save_as or "result", out_cols, title=title or save_as or "",
                               made_by={"tool": "sql", "args": {"query": query}}, parents=parents, ask=ask,
                               max_rows=max_rows, max_bytes=max_bytes)
        except WorkspaceError as exc:         # too many columns, another writer open: told, never raised
            text = hide(str(exc))
            return SqlResult(ok=False, text=text, error=text, seconds=time.monotonic() - started)
        preview: list[list[str]] = []
        # Memory and time are bounded by bytes, not rows: a batch starts at one row and grows while rows are narrow,
        # to about FETCH_BYTES of data (CHUNK_ROWS at most); the writer flushes by bytes too; the deadline is
        # checked after every row, so Python's own work on wide rows cannot run past the limit either.
        fetch = 1
        while True:
            batch = cur.fetchmany(fetch)
            if not batch:
                break
            got = len(batch)
            before = writer.size
            for r in batch:
                if src_idx:
                    src = [r[i] for i in src_idx] if len(src_idx) > 1 else r[src_idx[0]]
                else:
                    src = make_src(r) if make_src else None
                vals = [r[i] for i in keep]
                cells = cell_map.row([r[i] for i in cells_idx], writer.counts, vals) if cell_map else None
                if not writer.add(vals, src, cells):
                    break
                if len(preview) < preview_rows:
                    preview.append(_preview_row(out_cols, vals, mask))
                if time.monotonic() > guard.deadline:
                    guard.timed_out = True
                    raise sqlite3.OperationalError("interrupted")
            batch = r = vals = None                    # the batch is let go before the next one is fetched
            if writer.capped:
                break
            if guard.progress():                       # the deadline, and the caller's stop, once a batch
                raise sqlite3.OperationalError("interrupted")
            per_row = max(1, (writer.size - before) // got)
            fetch = max(1, min(CHUNK_ROWS, fetch * 2, FETCH_BYTES // per_row))
        capped = writer.capped
        writer.counts["sources_cut"] += guard.sources_cut
        info = writer.close()
        writer = None
        took = time.monotonic() - started
        summaries = info.stats.get("columns", {})
        if mask is not None:
            # an ID column's (SSN, DOB ...) smallest and largest values are its values: not shown
            summaries = {c: {k: v for k, v in s.items() if k not in ("numbers", "dates")}
                         if column_token(c) else s for c, s in summaries.items()}
        # the checks of the result have a time of their own: a query that ended just within its limit lost its warnings without a word
        guard.deadline = clock.deadline = max(guard.deadline, time.monotonic() + NOTES_SECONDS)
        none = evidence.explain(conn, query, info, _of_select(query), _quoted_name)
        added = _added_up(conn, query) if info.n_rows and not none else ""
        read: set[str] = set()
        text = hide(_ai_text(info, preview, summaries, took, prov, capped) + (f"\n{none.result}" if none and none.result else "") + _repeat_warning(conn, query) +
                    _column_hint(conn, query) + added + _rests_on(ws, conn, query, info, read) + _copies_left_out(conn, query))
        notes = [hide(n) for n in [none.note if none else "", whole, _checked(_day_filter_note, conn, query), *(_checked(make, conn, *what) if info.n_rows else "" for make, *what in (
            (_summed_note, query), (_text_math_note, query), (_twice_joined_note, query), (_names_put_together_note, query),
            (_each_period_note, written, query), (docrows.notes, query))), *_sheet_notes(conn, query),
                                   _empty_note(conn, query, info), ADDED_NOTE if added else "", evidence.TWO_SETS if evidence.MIXED in text else "",
                                   NOTES_CUT if guard.timed_out or guard.stopped else ""] if n]
        log.info("workspace %s: sql saved result %d (%d rows) in %.2f s", ws.chat_id[:6], info.id, info.n_rows, took)
        return SqlResult(ok=True, text=text, info=info, columns=list(info.columns), preview=preview,
                         summaries=summaries, seconds=took, capped=capped, provenance=prov, notes=notes, read=read)
    except (sqlite3.Error, sqlite3.Warning) as exc:
        if writer is not None:
            writer.abort()
        text = hide(_error_text(exc, guard, seconds))
        log.info("workspace %s: sql failed (%s%s)", ws.chat_id[:6], type(exc).__name__,
                 ", time limit" if guard.timed_out else "")
        return SqlResult(ok=False, text=text, error=text, seconds=time.monotonic() - started)
    except MemoryError:
        # SQLite's heap limit (MAX_SQLITE_HEAP) or Python's own: a query making huge values, many at a time
        if writer is not None:
            writer.abort()
        text = (f"The query needed more memory than one query may use (about {QUERY_HEAP // 1024 ** 2:,} MB); "
                "nothing was saved. Select fewer or smaller columns, or filter earlier.")
        log.info("workspace %s: sql failed (out of memory)", ws.chat_id[:6])
        return SqlResult(ok=False, text=text, error=text, seconds=time.monotonic() - started)
    except BaseException:
        if writer is not None:
            writer.abort()
        raise
    finally:
        if busy_set:
            try:
                ws.conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")
            except sqlite3.Error:
                pass
        clock.__exit__(None, None, None)
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _parents(ws: Workspace, guard: _Guard) -> list[str]:
    """The saved results a query read (its lineage), by name."""
    tables = {t for db, t in guard.read_tables if db == "ws" and t.startswith("rs_")}
    if not tables:
        return []
    names = [r[0] for r in ws.conn.execute(
        f"SELECT name FROM results WHERE tbl IN ({','.join('?' * len(tables))}) ORDER BY id", sorted(tables))]
    return names


__all__ = ["Workspace", "ResultWriter", "ResultInfo", "ResultSource", "Row", "Page", "SqlResult", "WorkspaceError",
           "run_sql", "schema_text", "available_views", "open_query_connection", "parse_src", "email_ids",
           "source_emails", "unique_columns", "chat_of", "chat_for_new", "chat_dir", "valid_chat_id",
           "remove_chat_if_unused", "DATASET_VIEWS", "FLAGS", "REF_RE", "MAX_RESULT_ROWS", "SQL_SECONDS",
           "CHATS_DIR", "WORKSPACE_FILE"]
