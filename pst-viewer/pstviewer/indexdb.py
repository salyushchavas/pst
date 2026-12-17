"""index.db: the question index built next to mail.db (attachment text, skills, email types, conversations,
people and candidates). Everything except the builder opens it read-only, attached to a mail.db connection
as the schema "ix"."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import urllib.parse
from pathlib import Path

VERSION = 2

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE att_text(
  blob TEXT PRIMARY KEY,
  ext TEXT, filename TEXT,
  status TEXT NOT NULL,
  chars INTEGER, pages_read INTEGER,
  hidden_text INTEGER DEFAULT 0,
  is_resume INTEGER DEFAULT 0, is_tracker INTEGER DEFAULT 0,
  note TEXT,
  text TEXT,
  pages_total INTEGER);
CREATE VIRTUAL TABLE fts_att USING fts5(filename, text, content='att_text', content_rowid='rowid',
  tokenize='unicode61 remove_diacritics 2');
CREATE TABLE item_skills(item_id INTEGER, family TEXT, source TEXT,
  blob TEXT, hits INTEGER, first_term TEXT);
CREATE INDEX item_skills_family ON item_skills(family, item_id);
CREATE INDEX item_skills_item ON item_skills(item_id);
CREATE TABLE item_flags(item_id INTEGER PRIMARY KEY, mass INTEGER, mass_reasons TEXT,
  n_recipients INTEGER, n_skills_own INTEGER, resume_like_body INTEGER,
  doc_type TEXT, cues TEXT,
  conv TEXT NOT NULL);
CREATE INDEX item_flags_conv ON item_flags(conv);
CREATE INDEX item_flags_doc ON item_flags(doc_type);
CREATE TABLE people(pid INTEGER PRIMARY KEY, email TEXT UNIQUE, name TEXT, names TEXT,
  name_key TEXT, domain TEXT, kind TEXT,
  phones TEXT,
  n_from INTEGER, n_to INTEGER, first_at TEXT, last_at TEXT);
CREATE INDEX people_name_key ON people(name_key);
CREATE TABLE person_items(pid INTEGER, item_id INTEGER, role TEXT);
CREATE INDEX person_items_pid ON person_items(pid, item_id);
CREATE INDEX person_items_item ON person_items(item_id);
CREATE TABLE candidates(cid INTEGER PRIMARY KEY, name TEXT, name_key TEXT, emails TEXT, phones TEXT,
  how TEXT,
  blob TEXT, item_id INTEGER, pid INTEGER, skills TEXT,
  ambiguous INTEGER DEFAULT 0);
CREATE INDEX candidates_key ON candidates(name_key);
CREATE TABLE candidate_mentions(cid INTEGER, item_id INTEGER, blob TEXT, how TEXT,
  part TEXT);
CREATE INDEX cm_item ON candidate_mentions(item_id);
CREATE INDEX cm_cid ON candidate_mentions(cid);
"""

# Items the index reads: messages only, never calendar items, contacts, tasks, notes or exact duplicate copies.
ELIGIBLE_TYPES = ("mail", "post", "meeting", "report")
ELIGIBLE_SQL = "item_type IN ('mail','post','meeting','report') AND dup_of IS NULL"


def eligible_sql(alias: str = "i") -> str:
    """ELIGIBLE_SQL for a table alias: eligible_sql("i") -> "i.item_type IN (...) AND i.dup_of IS NULL"."""
    p = f"{alias}." if alias else ""
    return f"{p}item_type IN ('mail','post','meeting','report') AND {p}dup_of IS NULL"

_version_cache: dict[tuple[str, int, int], bool] = {}
_cache_lock = threading.Lock()


def index_dir(session_dir: Path) -> Path:
    return Path(session_dir) / "index"


def db_path(session_dir: Path) -> Path:
    return index_dir(session_dir) / "index.db"


def status(session_dir: Path) -> dict:
    """index/status.json, or {"state": "missing"} when there is none (or it cannot be read)."""
    try:
        data = json.loads((index_dir(session_dir) / "status.json").read_text())
    except (OSError, ValueError):
        return {"state": "missing"}
    return data if isinstance(data, dict) and data.get("state") else {"state": "missing"}


def ro_uri(path: Path) -> str:
    """A read-only SQLite URI for the file. The path is percent-encoded, so "?", "#" and "%" in folder
    names are safe."""
    return "file:" + urllib.parse.quote(str(Path(path).resolve())) + "?mode=ro"


def _version_ok(path: Path) -> bool:
    try:
        st = path.stat()
    except OSError:
        return False
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _cache_lock:
        if key in _version_cache:
            return _version_cache[key]
    ok = False
    try:
        conn = sqlite3.connect(ro_uri(path), uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            ok = bool(row) and str(row[0]) == str(VERSION)
        finally:
            conn.close()
    except sqlite3.Error:
        ok = False
    with _cache_lock:
        if len(_version_cache) > 256:
            _version_cache.clear()
        _version_cache[key] = ok
    return ok


def ready(session_dir: Path) -> bool:
    """True when the index was built completely for this version of the program."""
    if status(session_dir).get("state") != "ready":
        return False
    return _version_ok(db_path(session_dir))


def has_index(conn: sqlite3.Connection) -> bool:
    """True when the index is attached to this connection as "ix"."""
    try:
        return any(row[1] == "ix" for row in conn.execute("PRAGMA database_list"))
    except sqlite3.Error:
        return False


def attach(conn: sqlite3.Connection, session_dir: Path) -> bool:
    """Attach index.db read-only as "ix" when it is ready. The connection MUST have been opened with
    uri=True (store.connect(readonly=True) and open_mail() are); otherwise SQLite would treat the URI as a
    plain file name, which is detected here and refused."""
    if has_index(conn):
        return True
    if not ready(session_dir):
        return False
    path = db_path(session_dir).resolve()
    conn.execute("ATTACH DATABASE ? AS ix", (ro_uri(path),))
    attached = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "ix"), "")
    if not attached or Path(attached).resolve() != path:
        conn.execute("DETACH DATABASE ix")
        if attached and Path(attached).name.startswith("file:"):
            try:
                os.unlink(attached)
            except OSError:
                pass
        raise ValueError("indexdb.attach needs a connection opened with uri=True.")
    return True


def open_mail(session_dir: Path) -> sqlite3.Connection:
    """mail.db opened read-only (URI mode), rows as sqlite3.Row, with the index attached when it is ready."""
    conn = sqlite3.connect(ro_uri(Path(session_dir) / "mail.db"), uri=True, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        attach(conn, session_dir)
    except Exception:
        conn.close()
        raise
    return conn


def owner(conn: sqlite3.Connection) -> dict:
    """{"email", "domain", "names"} of the mailbox owner, from the attached index."""
    rows = {r[0]: r[1] for r in conn.execute(
        "SELECT key, value FROM ix.meta WHERE key IN ('owner_email','owner_domain','owner_names')")}
    try:
        names = json.loads(rows.get("owner_names") or "[]")
    except ValueError:
        names = []
    return {"email": rows.get("owner_email") or "", "domain": rows.get("owner_domain") or "",
            "names": names if isinstance(names, list) else []}


__all__ = ["SCHEMA", "VERSION", "ELIGIBLE_TYPES", "ELIGIBLE_SQL", "eligible_sql", "index_dir", "db_path", "ready", "status",
           "ro_uri", "open_mail", "attach", "has_index", "owner"]
