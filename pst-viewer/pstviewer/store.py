"""The temporary per-file SQLite database (mail.db) that the viewer reads from."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS folders(
    id INTEGER PRIMARY KEY,
    parent_id INTEGER,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    depth INTEGER NOT NULL,
    kind TEXT NOT NULL,
    expected INTEGER,
    count INTEGER NOT NULL DEFAULT 0,
    unread INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,  -- items deliberately not shown (internal Outlook items, empty stubs)
    errors INTEGER NOT NULL DEFAULT 0,   -- items that could not be read
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS items(
    id INTEGER PRIMARY KEY,
    folder_id INTEGER NOT NULL,
    node_id INTEGER,
    parent_item_id INTEGER,
    provenance TEXT NOT NULL DEFAULT 'normal',
    item_type TEXT NOT NULL,
    message_class TEXT,
    subject TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    sender_email TEXT NOT NULL DEFAULT '',
    sender_domain TEXT NOT NULL DEFAULT '',
    sender_text TEXT NOT NULL DEFAULT '',
    to_text TEXT NOT NULL DEFAULT '',
    cc_text TEXT NOT NULL DEFAULT '',
    bcc_text TEXT NOT NULL DEFAULT '',
    recipients_text TEXT NOT NULL DEFAULT '',
    sent_at TEXT,
    received_at TEXT,
    date TEXT,
    size INTEGER,
    importance INTEGER,
    sensitivity INTEGER,
    is_read INTEGER NOT NULL DEFAULT 1,
    is_flagged INTEGER NOT NULL DEFAULT 0,
    att_count INTEGER NOT NULL DEFAULT 0,
    att_names TEXT NOT NULL DEFAULT '',
    categories TEXT NOT NULL DEFAULT '[]',
    message_id TEXT,
    in_reply_to TEXT,
    thread_key TEXT,
    thread_size INTEGER NOT NULL DEFAULT 1,
    body_kind TEXT NOT NULL DEFAULT 'none',
    body_text TEXT NOT NULL DEFAULT '',   -- first MAX_BODY_TEXT characters (search index copy)
    body_full BLOB,                       -- zlib: the whole text, only when longer than body_text
    body_html TEXT,
    raw_html BLOB,
    remote_images INTEGER NOT NULL DEFAULT 0,
    preview TEXT NOT NULL DEFAULT '',
    headers TEXT,
    crypto TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    topics TEXT NOT NULL DEFAULT '[]',
    direction TEXT NOT NULL DEFAULT '',
    dup_of INTEGER,
    start_at TEXT,
    end_at TEXT,
    location TEXT,
    recurrence TEXT,
    all_day INTEGER NOT NULL DEFAULT 0,
    details TEXT NOT NULL DEFAULT '{}',
    extra_text TEXT NOT NULL DEFAULT '',  -- searchable contact/calendar/task fields
    cal_data TEXT,                        -- JSON: recurrence rule, exceptions, time zone (for .ics)
    dup_key TEXT,
    quality TEXT,
    damaged INTEGER NOT NULL DEFAULT 0    -- something of it could not be read whole (its notes say what)
);
CREATE INDEX IF NOT EXISTS ix_items_folder_date ON items(folder_id, date);
CREATE INDEX IF NOT EXISTS ix_items_date ON items(date);
CREATE INDEX IF NOT EXISTS ix_items_type ON items(item_type, date);
CREATE INDEX IF NOT EXISTS ix_items_sender ON items(sender_email);
CREATE INDEX IF NOT EXISTS ix_items_thread ON items(thread_key);
CREATE INDEX IF NOT EXISTS ix_items_msgid ON items(message_id);
CREATE INDEX IF NOT EXISTS ix_items_parent ON items(parent_item_id);
CREATE INDEX IF NOT EXISTS ix_items_node ON items(folder_id, node_id);
CREATE TABLE IF NOT EXISTS recipients(
    item_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_recipients_item ON recipients(item_id);
CREATE TABLE IF NOT EXISTS attachments(
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    filename TEXT NOT NULL,
    ext TEXT NOT NULL DEFAULT '',
    mime TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    blob TEXT,
    method TEXT NOT NULL,
    content_id TEXT,
    inline INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'other',
    embedded_item_id INTEGER,
    note TEXT
);
CREATE INDEX IF NOT EXISTS ix_attachments_item ON attachments(item_id);
CREATE TABLE IF NOT EXISTS errors(
    id INTEGER PRIMARY KEY,
    folder_id INTEGER,
    node TEXT,
    message TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    subject, sender_text, recipients_text, body_text, att_names, extra_text,
    content='items', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2', prefix='2 3'
);
"""


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30, check_same_thread=False)
    else:
        conn = sqlite3.connect(str(path), timeout=60)
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def create(path: Path) -> sqlite3.Connection:
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn
