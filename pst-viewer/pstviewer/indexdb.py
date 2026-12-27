"""index.db: the question index built next to mail.db (attachment text, every spreadsheet row and table, skills,
email types, conversations, people and candidates). Everything except the builder opens it read-only, attached to
a mail.db connection as the schema "ix"."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import urllib.parse
from pathlib import Path

from . import documents

VERSION = 9
# Index versions the readers still understand: an older one lacks only newer tables (version 2 has no spreadsheet
# tables), and code that needs those checks has_sheets(). The server still rebuilds an older index before it answers
# questions (ready() is for this VERSION only). Version 3 (sheet rows without tables, never released) is not read:
# its sheet_rows have another shape, so it is built again like a missing index. Version 4 lacks sheet_dates: dates
# whose day and month Excel swapped are still wrong in its rows (sheetdates.py). Version 5 reads spreadsheets the old way: names
# that begin with "Total" as totals, headings of years as records, merged cells only in their first row. Version 6 lacks the rows of
# PDF tables drawn column by column (pdfrows.py). Version 7 lacks the tables and fields of PDF files (doc_files and the tables after it:
# has_docs()), and the letters a PDF gives only beside its drawn text.
READABLE_VERSIONS = (2, 4, 5, 6, 7, 8, 9)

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
CREATE TABLE sheet_tabs(blob TEXT, tab INTEGER, name TEXT, hidden INTEGER, header_row INTEGER,
  header TEXT, title TEXT, n_rows INTEGER, status TEXT, note TEXT, repeated_headers INTEGER DEFAULT 0,
  n_tables INTEGER DEFAULT 0,
  PRIMARY KEY(blob, tab));
CREATE TABLE sheet_tables(blob TEXT, tab INTEGER, seg INTEGER, kind TEXT, first_row INTEGER, last_row INTEGER,
  first_col INTEGER, last_col INTEGER, header_row INTEGER, header TEXT, title TEXT, n_rows INTEGER,
  repeated_headers INTEGER DEFAULT 0,
  PRIMARY KEY(blob, tab, seg));
CREATE TABLE sheet_rows(blob TEXT, tab INTEGER, seg INTEGER, row_no INTEGER, role TEXT, cells TEXT, row_hash TEXT,
  PRIMARY KEY(blob, tab, seg, row_no));
CREATE INDEX sheet_rows_hash ON sheet_rows(row_hash);
CREATE TABLE sheet_dates(blob TEXT, tab INTEGER, seg INTEGER, row_no INTEGER, col INTEGER, was TEXT, now TEXT,
  PRIMARY KEY(blob, tab, seg, row_no, col));
CREATE TABLE doc_files(blob TEXT PRIMARY KEY, status TEXT, note TEXT, pages INTEGER, pages_total INTEGER, unplaced INTEGER,
  n_tables INTEGER, n_rows INTEGER, n_fields INTEGER, first_at TEXT, same_as TEXT);
CREATE TABLE doc_tables(blob TEXT, tab INTEGER, seg INTEGER, header TEXT, header_row INTEGER, title TEXT, n_rows INTEGER,
  note TEXT, checked TEXT,
  PRIMARY KEY(blob, tab, seg));
CREATE TABLE doc_rows(blob TEXT, tab INTEGER, seg INTEGER, row_no INTEGER, role TEXT, cells TEXT,
  PRIMARY KEY(blob, tab, seg, row_no));
CREATE TABLE doc_fields(blob TEXT, tab INTEGER, n INTEGER, line INTEGER, label TEXT, value TEXT,
  PRIMARY KEY(blob, tab, n));
""" + documents.SCHEMA

# The spreadsheet tables (sheets.py, filled by preindex), for every distinct spreadsheet attachment
# (blob = attachments.blob):
# - sheet_tabs: one row per sheet (tab = its position in the workbook from 0, hidden sheets included). header,
#   header_row and title are its main table's (the one with the most rows), n_rows = its rows other than header
#   rows, n_tables = how many tables it holds. A file that could not be read (or only partly) has one more row
#   with tab = -1 and n_rows 0 whose status says why (locked, unsupported, too_large, too_slow, failed, empty),
#   so no spreadsheet is ever missing from the tables without a reason.
# - sheet_tables: the segments of each sheet (seg from 0, top to bottom then left to right): kind "table" (with
#   its own header JSON list, header_row, title) or "text" (rows that belong to no table: titles, notes, blocks of
#   "Label: value" lines). first_row..last_row are sheet row numbers; first_col..last_col sheet columns (A = 1).
# - sheet_rows: EVERY non-empty row of every sheet, in the segment it belongs to (a row is in two segments only
#   when two side-by-side tables share it). cells = JSON list starting at the segment's first_col, aligned to its
#   header; role = header (the header row, and rows repeating it), data, summary (a total/average row: a flag,
#   not a reason to drop it), note (a note line inside a table), text (a text segment's row); row_hash =
#   sheets.row_hash. Every row of every table: sheet_rows JOIN sheet_tables USING(blob, tab, seg) WHERE
#   kind = 'table' AND role IN ('data', 'summary').
# - sheet_dates: the cells whose day and month the spreadsheet program had swapped (sheetdates.put_right): col = the
#   cell's place in cells from 0, was = the date the file holds, now = the right one, which cells holds.
SHEET_FILE_TAB = -1
# The tables of PDF files (pdftables.py, filled by preindex), for every distinct PDF attachment. They have the shape of the sheet tables,
# so a row's reference is the same "s:<blob>:<tab>:<seg>:<row>", but they are tables of their own: a spreadsheet's rows are what somebody typed into
# cells, these were found by where words stand on a page.
# - doc_files: one row per PDF, also one that could not be read (status, note). unplaced = pages without places (their plain text only);
#   first_at = when it first came by email; same_as = the file with the same words this one is a second copy of (NULL for all others).
# - doc_tables: tab = the page from 0, seg = the table on it. note = what could not be told for sure, checked = what arithmetic said.
# - doc_rows: row_no = the line on the page. role as in sheet_rows (header, data, summary, note).
# - doc_fields: the "Label: value" lines and boxes of each page.
# - doc_heads: one row per PDF that is an invoice, a quote, an order or the like (documents.py): its number, own date, total, who it is for, who sent it, and
#   its family: the files that are the same document in another version (version 1 = the first that came, versions = how many).

# Items the index reads: messages only, never calendar items, contacts, tasks, notes or exact duplicate copies.
ELIGIBLE_TYPES = ("mail", "post", "meeting", "report")
ELIGIBLE_SQL = "item_type IN ('mail','post','meeting','report') AND dup_of IS NULL"


def eligible_sql(alias: str = "i") -> str:
    """ELIGIBLE_SQL for a table alias: eligible_sql("i") -> "i.item_type IN (...) AND i.dup_of IS NULL"."""
    p = f"{alias}." if alias else ""
    return f"{p}item_type IN ('mail','post','meeting','report') AND {p}dup_of IS NULL"

_version_cache: dict[tuple[str, int, int], str] = {}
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


def _built_version(path: Path) -> str:
    """meta.version of the index file ("" when there is none or it cannot be read), cached by file identity."""
    try:
        st = path.stat()
    except OSError:
        return ""
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _cache_lock:
        if key in _version_cache:
            return _version_cache[key]
    version = ""
    try:
        conn = sqlite3.connect(ro_uri(path), uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            version = str(row[0]) if row and row[0] is not None else ""
        finally:
            conn.close()
    except sqlite3.Error:
        version = ""
    with _cache_lock:
        if len(_version_cache) > 256:
            _version_cache.clear()
        _version_cache[key] = version
    return version


def _version_ok(path: Path) -> bool:
    return _built_version(path) == str(VERSION)


def ready(session_dir: Path) -> bool:
    """True when the index was built completely for this version of the program."""
    if status(session_dir).get("state") != "ready":
        return False
    return _version_ok(db_path(session_dir))


def readable(session_dir: Path) -> bool:
    """True when the index was built completely by this version or by an older one the readers still understand
    (READABLE_VERSIONS). Search and the Ask tools attach such an index; the server rebuilds it all the same."""
    if status(session_dir).get("state") != "ready":
        return False
    return _built_version(db_path(session_dir)) in {str(v) for v in READABLE_VERSIONS}


def build_status(session_dir: Path) -> dict:
    """status() for deciding whether to build: an index made by another version of the program counts as
    "missing", so it is built again (and the panel says the mailbox is being prepared, not "Ready.")."""
    st = status(session_dir)
    if st.get("state") == "ready" and not ready(session_dir):
        return {"state": "missing"}
    return st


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
    if not readable(session_dir):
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


def has_sheets(conn: sqlite3.Connection) -> bool:
    """True when the attached index has the spreadsheet tables (an index of version 2 does not)."""
    try:
        return conn.execute("SELECT 1 FROM ix.sqlite_master WHERE type='table' AND name='sheet_tables'").fetchone() \
            is not None
    except sqlite3.Error:
        return False


def has_docs(conn: sqlite3.Connection) -> bool:
    """True when the attached index has the tables of PDF files (one before version 8 does not)."""
    try:
        return conn.execute("SELECT 1 FROM ix.sqlite_master WHERE type='table' AND name='doc_rows'").fetchone() is not None
    except sqlite3.Error:
        return False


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


__all__ = ["SCHEMA", "VERSION", "READABLE_VERSIONS", "SHEET_FILE_TAB", "ELIGIBLE_TYPES", "ELIGIBLE_SQL", "eligible_sql",
           "index_dir", "db_path", "ready", "readable", "build_status", "status", "ro_uri", "open_mail", "attach",
           "has_index", "has_sheets", "has_docs", "owner"]
