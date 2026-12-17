"""One ask's storage: ask.db (WAL), events.jsonl and state.json, plus the dataclasses every Ask module shares.

Layout of an ask folder (<session>/asks/<aid>/):
  ask.db         plan, search results, units and blocks sent to the AI, facts, rows, versions, tasks, usage
  events.jsonl   progress events, one JSON object per line; written only by the holder (spec 3.4)
  state.json     the current state; written only by the holder, atomically

ask.db holds ids, labels, subjects, short quotes and the masked block text that was sent; never whole bodies.
Every multi-statement write runs inside BEGIN IMMEDIATE, so the child and the web process (which writes a few
rows through table.apply_local, table.undo and add_task) never interleave half-done changes.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# The chat about one question: each message typed after its answer (a change, a file asked for) and the reply.
# Rows, not a meta value: the server and the job write it at the same time, and a row is written whole.
CHAT_SCHEMA = """CREATE TABLE IF NOT EXISTS chat(n INTEGER PRIMARY KEY, created TEXT, text TEXT, reply TEXT,
  state TEXT, fmt TEXT, task_id INTEGER, rows INTEGER, ask TEXT, plan TEXT);"""
CHAT_MAX = 200
# working: the AI is on it; done: the table changed; said: a reply with no change; error; file: a download of
# this answer; new: another question (reply holds it, written out in full) not asked yet; asked: that question
# was asked (ask holds its id).
CHAT_STATES = ("working", "done", "said", "error", "file", "new", "asked")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS stages(n INTEGER PRIMARY KEY, name TEXT, label TEXT, count INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS piles(name TEXT PRIMARY KEY, label TEXT, count INTEGER, sample TEXT);
CREATE TABLE IF NOT EXISTS ranked(conv TEXT PRIMARY KEY, rank INTEGER, score REAL, match TEXT,
  item_ids TEXT, cids TEXT, title TEXT, first_date TEXT, last_date TEXT, status TEXT DEFAULT 'queued');
CREATE INDEX IF NOT EXISTS ranked_status ON ranked(status, rank);
CREATE TABLE IF NOT EXISTS units(unit_id TEXT PRIMARY KEY, conv TEXT, part INTEGER, rank INTEGER,
  item_ids TEXT, blobs TEXT, est_tokens INTEGER, multi_candidate INTEGER, cids TEXT, match TEXT,
  title TEXT, first_date TEXT, last_date TEXT, text_sha TEXT, status TEXT DEFAULT 'unread');
CREATE INDEX IF NOT EXISTS units_conv ON units(conv);
-- A message longer than one unit part is split over several parts and its B0 header is repeated in each,
-- so the same block id can occur in two units (with identical text). Hence the key is (unit_id, block_id).
CREATE TABLE IF NOT EXISTS blocks(block_id TEXT NOT NULL, unit_id TEXT NOT NULL, item_id INTEGER, blob TEXT,
  kind TEXT, seq INTEGER, text TEXT, PRIMARY KEY(unit_id, block_id));
CREATE INDEX IF NOT EXISTS blocks_unit ON blocks(unit_id, seq);
CREATE INDEX IF NOT EXISTS blocks_id ON blocks(block_id);
CREATE TABLE IF NOT EXISTS items_meta(item_id INTEGER PRIMARY KEY, date TEXT, sender TEXT, recipients TEXT,
  subject TEXT, folder TEXT, att_names TEXT);
CREATE TABLE IF NOT EXISTS links(n INTEGER PRIMARY KEY, cid INTEGER, name TEXT, name_key TEXT, emails TEXT,
  phones TEXT, family TEXT, label TEXT, item_id INTEGER, blob TEXT, how TEXT, quote TEXT);
CREATE TABLE IF NOT EXISTS tasks(task_id INTEGER PRIMARY KEY, kind TEXT, unit_ids TEXT, fields TEXT,
  payload TEXT, priority INTEGER, status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, round INTEGER,
  note TEXT, created TEXT);
CREATE INDEX IF NOT EXISTS tasks_pending ON tasks(status, priority, task_id);
CREATE TABLE IF NOT EXISTS facts(fact_id INTEGER PRIMARY KEY, task_id INTEGER, unit_id TEXT, grp TEXT,
  row_key TEXT, about TEXT, field TEXT, value TEXT, value_norm TEXT, cite TEXT, block_id TEXT, item_id INTEGER,
  blob TEXT, quote TEXT, q_start INTEGER, q_end INTEGER, verdict TEXT, origin TEXT, round INTEGER, created TEXT,
  note TEXT);
CREATE INDEX IF NOT EXISTS facts_row ON facts(row_key, field);
CREATE INDEX IF NOT EXISTS facts_grp ON facts(grp);
CREATE TABLE IF NOT EXISTS rows(row_id INTEGER PRIMARY KEY, row_key TEXT, anchored INTEGER, info TEXT);
CREATE TABLE IF NOT EXISTS row_ids(key TEXT PRIMARY KEY, row_id INTEGER);
CREATE TABLE IF NOT EXISTS review(n INTEGER PRIMARY KEY, row_id INTEGER, about TEXT, field TEXT, value TEXT,
  verdict TEXT, fact_id INTEGER, reason TEXT);
CREATE TABLE IF NOT EXISTS versions(v INTEGER PRIMARY KEY, parent INTEGER, created TEXT, label TEXT, ops TEXT,
  origin TEXT);
CREATE TABLE IF NOT EXISTS usage(n INTEGER PRIMARY KEY, purpose TEXT, model TEXT, prompt INTEGER,
  completion INTEGER, reasoning INTEGER, cached INTEGER, ms INTEGER, status TEXT, round INTEGER, created TEXT);
""" + CHAT_SCHEMA


# ask.db's schema version (PRAGMA user_version). A new ask is made at SCHEMA_VERSION; an older ask.db is brought up
# to it when it is opened, one step at a time: MIGRATIONS[n] takes a database from version n to n + 1, inside one
# transaction. Version 0 is every ask.db made before the version was kept: its schema is version 1's.
SCHEMA_VERSION = 1


def _migrate_0_to_1(c: sqlite3.Connection) -> None:
    """Nothing changes: version 1 is the schema as it was before the version was kept."""


MIGRATIONS = {0: _migrate_0_to_1}


def _as_v(value) -> int:
    """A version number read from meta: a whole number of at least 1 within SQLite's range, else 1 (the first
    version, which every ask has) so a damaged value never stops the table from opening."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 1
    v = int(value)
    return v if 1 <= v < 2 ** 63 else 1

# Task kinds and their meaning are in spec 3.3 / 4.3.5. Statuses: pending|running|done|failed|held.
CHAT_TASK_KINDS = ("refine", "read_more")    # the kinds a chat message waits for (closed with it)
TASK_KINDS = ("extract", "refine", "ops", "replan", "read_more")
MAX_TASK_ATTEMPTS = 3

# Usage rows whose status means the request reached the AI service (and may have used allowance).
_SPENT_STATUSES = ("ok", "bad_output", "truncated", "refused")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(text: str | None, default: Any = None) -> Any:
    if text is None:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


# --------------------------------------------------------------------------------------------- dataclasses

@dataclass(slots=True)
class Filters:
    events: list[str]
    event_filter_required: bool
    skills: list[str]
    skill_words: list[str]
    skill_meaning: str            # job|resume|any
    date_from: str | None
    date_to: str | None
    date_meaning: str             # event|email
    company: str | None


@dataclass(slots=True)
class Plan:
    route: str                    # table|directory|person|mails|answer (unsupported: older stored plans only)
    row_kind: str                 # candidate|event|requirement|person_event|mail
    row_definition: str
    columns: list[dict]           # [{"key","label","field","hidden"}]
    skills: list[str]             # skill families (resolved)
    skill_words: list[str]        # the user's words for skills outside the taxonomy (plain words; funnel
                                  # passes each through search._fts_term before use)
    skill_meaning: str
    events: list[str]
    event_filter_required: bool
    date_from: str | None
    date_to: str | None
    date_meaning: str
    person: str | None
    company: str | None
    extra_terms: list[str]
    assumptions: list[str]
    note: str | None
    source: str                   # ai|rules|quick
    direction: str = "any"        # mails: sent|received|any, as seen from the mailbox's owner ("we")
    file_kinds: list[str] = field(default_factory=list)   # files: pdf, word, resume ... (files.KINDS)
    name_terms: list[str] = field(default_factory=list)   # files: words of the file's name
    any_terms: bool = False       # files: any one of extra_terms is enough ("java or python"), not all of them
    any_names: bool = False       # files: any one of name_terms is enough ("named resume or tracker")
    folder: str = ""              # files: only the emails in this mailbox folder ("inbox", "sent items")
    search: str = ""              # the AI's search-box query for the question: only conversations with an email
                                  # it finds are read (search.ask_clause), as the search box would find them

    def filters(self) -> Filters:
        return Filters(events=list(self.events), event_filter_required=bool(self.event_filter_required),
                       skills=list(self.skills), skill_words=list(self.skill_words),
                       skill_meaning=self.skill_meaning, date_from=self.date_from, date_to=self.date_to,
                       date_meaning=self.date_meaning, company=self.company)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Plan":
        """Tolerant of missing keys (older stored plans), so a stored plan always loads."""
        defaults: dict[str, Any] = {
            "route": "table", "row_kind": "candidate", "row_definition": "", "columns": [], "skills": [],
            "skill_words": [], "skill_meaning": "any", "events": [], "event_filter_required": False,
            "date_from": None, "date_to": None, "date_meaning": "event", "person": None, "company": None,
            "extra_terms": [], "assumptions": [], "note": None, "source": "ai", "direction": "any",
            "file_kinds": [], "name_terms": [], "any_terms": False, "any_names": False, "folder": "",
            "search": "",
        }
        names = {f.name for f in fields(cls)}
        merged = {**defaults, **{k: v for k, v in (data or {}).items() if k in names}}
        return cls(**merged)


# Answers whose rows are stored whole, as ready cells, instead of being rebuilt from the AI's facts: the people in
# the mailbox, a list of emails, and the emails a written answer quotes. Their tables take only changes that need
# no AI (hide, sort, filter rows, delete rows); "only 2024" asks the question again instead.
STATIC_ROUTES = ("directory", "mails", "files", "answer")
# Kinds of ask built at once in the web process, with no AI and no place in the AI queue.
STATIC_KINDS = ("directory", "mails", "files")


def is_static(store, plan: "Plan | None") -> bool:
    """Is this ask's table made of stored cells (STATIC_ROUTES)? `store` is the ask's AskStore."""
    return (plan is not None and plan.route in STATIC_ROUTES) or store.get("kind") in STATIC_KINDS


@dataclass(slots=True)
class Ranked:
    conv: str
    rank: int
    score: float
    match: str
    item_ids: list[int]
    cids: list[int]
    title: str
    first_date: str
    last_date: str
    status: str = "queued"        # queued|unit|over_cap


@dataclass(slots=True)
class Unit:
    unit_id: str
    conv: str
    part: int
    rank: int
    item_ids: list[int]
    blobs: list[str]
    est_tokens: int
    multi_candidate: bool
    cids: list[int]
    match: str
    title: str
    first_date: str
    last_date: str
    text_sha: str
    status: str = "unread"        # unread|read|failed


@dataclass(slots=True)
class Block:
    block_id: str
    unit_id: str
    item_id: int | None
    blob: str | None
    kind: str                     # header|text|quote|signature|table_row|tracker_row|att_header
    seq: int
    text: str


@dataclass(slots=True)
class ItemMeta:
    item_id: int
    date: str
    sender: str
    recipients: str
    subject: str
    folder: str
    att_names: str


@dataclass(slots=True)
class Link:
    cid: int
    name: str
    name_key: str
    emails: list[str]
    phones: list[str]
    family: str
    label: str
    item_id: int
    blob: str | None
    how: str                      # resume|subject|mention
    quote: str


@dataclass(slots=True)
class Task:
    task_id: int
    kind: str
    unit_ids: list[str]
    fields: list[str]
    payload: dict
    priority: int
    status: str
    attempts: int
    round: int
    note: str | None


@dataclass(slots=True)
class Fact:
    fact_id: int | None
    task_id: int
    unit_id: str | None
    grp: str
    row_key: str
    about: str
    field: str
    value: str
    value_norm: str
    cite: str
    block_id: str | None
    item_id: int | None
    blob: str | None
    quote: str
    q_start: int
    q_end: int
    verdict: str
    origin: str                   # ai|header|resume|subject
    round: int
    note: str | None = None       # the exact plain reason when a check failed (verify sets it); shown in Needs review
    #                               (on a verified date: verify.SENT_DATE, only the date its email was sent;
    #                               verify.STATED_DATE, a date the app read from the email's own sentence)


@dataclass(slots=True)
class Row:
    row_id: int
    row_key: str
    anchored: bool
    info: dict                    # format owned by table.py (B4); opaque here


@dataclass(slots=True)
class ReviewEntry:
    row_id: int | None
    about: str
    field: str
    value: str
    verdict: str
    fact_id: int | None
    reason: str


@dataclass(slots=True)
class JobLimits:
    """Limits for one ask child. Lives here so askread and refine can use it without importing askjob."""
    tpm: int
    rpd: int
    tpd: int
    max_request_tokens: int
    max_output_tokens: int
    units_per_call: int
    data_tokens: int
    unit_tokens: int
    resume_tokens: int
    max_units: int
    person_max_units: int
    wave: int
    owner_set: frozenset = frozenset()     # which of tpm, rpd, tpd the site's owner set (caps; see ratelimit)
    batch_set: frozenset = frozenset()     # which batch sizes the owner set: kept as set on a paid plan

    # config attribute -> (field, spec default). Read with getattr so a missing setting falls back safely.
    _CONFIG = {
        "GROQ_TOKENS_PER_MINUTE": ("tpm", 8000),
        "GROQ_REQUESTS_PER_DAY": ("rpd", 1000),
        "GROQ_TOKENS_PER_DAY": ("tpd", 200000),
        "AI_MAX_REQUEST_TOKENS": ("max_request_tokens", 6500),
        "AI_MAX_OUTPUT_TOKENS": ("max_output_tokens", 2500),
        "ASK_UNITS_PER_CALL": ("units_per_call", 3),
        "ASK_DATA_TOKENS": ("data_tokens", 2600),
        "ASK_UNIT_TOKENS": ("unit_tokens", 1300),
        "ASK_RESUME_TOKENS": ("resume_tokens", 700),
        "ASK_MAX_UNITS": ("max_units", 400),
        "ASK_PERSON_MAX_UNITS": ("person_max_units", 40),
        "ASK_WAVE": ("wave", 30),
    }

    @classmethod
    def from_config(cls) -> "JobLimits":
        from . import config
        values = {}
        for attr, (name, default) in cls._CONFIG.items():
            try:
                values[name] = int(getattr(config, attr, default))
            except (TypeError, ValueError):
                values[name] = default
        values["owner_set"] = frozenset(getattr(config, "GROQ_LIMITS_SET", frozenset()))
        values["batch_set"] = frozenset(getattr(config, "ASK_BATCH_SET", frozenset()))
        return cls(**values)


# --------------------------------------------------------------------------------------------- row mappers

def _ranked(r: sqlite3.Row) -> Ranked:
    return Ranked(conv=r["conv"], rank=r["rank"], score=r["score"], match=r["match"] or "",
                  item_ids=_loads(r["item_ids"], []), cids=_loads(r["cids"], []), title=r["title"] or "",
                  first_date=r["first_date"] or "", last_date=r["last_date"] or "", status=r["status"])


def _unit(r: sqlite3.Row) -> Unit:
    return Unit(unit_id=r["unit_id"], conv=r["conv"], part=r["part"], rank=r["rank"],
                item_ids=_loads(r["item_ids"], []), blobs=_loads(r["blobs"], []), est_tokens=r["est_tokens"] or 0,
                multi_candidate=bool(r["multi_candidate"]), cids=_loads(r["cids"], []), match=r["match"] or "",
                title=r["title"] or "", first_date=r["first_date"] or "", last_date=r["last_date"] or "",
                text_sha=r["text_sha"] or "", status=r["status"])


def _block(r: sqlite3.Row) -> Block:
    return Block(block_id=r["block_id"], unit_id=r["unit_id"], item_id=r["item_id"], blob=r["blob"],
                 kind=r["kind"], seq=r["seq"], text=r["text"] or "")


def _meta(r: sqlite3.Row) -> ItemMeta:
    return ItemMeta(item_id=r["item_id"], date=r["date"] or "", sender=r["sender"] or "",
                    recipients=r["recipients"] or "", subject=r["subject"] or "", folder=r["folder"] or "",
                    att_names=r["att_names"] or "")


def _link(r: sqlite3.Row) -> Link:
    return Link(cid=r["cid"], name=r["name"] or "", name_key=r["name_key"] or "", emails=_loads(r["emails"], []),
                phones=_loads(r["phones"], []), family=r["family"] or "", label=r["label"] or "",
                item_id=r["item_id"], blob=r["blob"], how=r["how"] or "", quote=r["quote"] or "")


def _task(r: sqlite3.Row) -> Task:
    return Task(task_id=r["task_id"], kind=r["kind"], unit_ids=_loads(r["unit_ids"], []),
                fields=_loads(r["fields"], []), payload=_loads(r["payload"], {}), priority=r["priority"],
                status=r["status"], attempts=r["attempts"], round=r["round"] or 0, note=r["note"])


def _fact(r: sqlite3.Row) -> Fact:
    return Fact(fact_id=r["fact_id"], task_id=r["task_id"], unit_id=r["unit_id"], grp=r["grp"] or "",
                row_key=r["row_key"] or "", about=r["about"] or "", field=r["field"] or "", value=r["value"] or "",
                value_norm=r["value_norm"] or "", cite=r["cite"] or "", block_id=r["block_id"], item_id=r["item_id"],
                blob=r["blob"], quote=r["quote"] or "", q_start=r["q_start"] or 0, q_end=r["q_end"] or 0,
                verdict=r["verdict"] or "", origin=r["origin"] or "", round=r["round"] or 0, note=r["note"])


def _review(r: sqlite3.Row) -> ReviewEntry:
    return ReviewEntry(row_id=r["row_id"], about=r["about"] or "", field=r["field"] or "", value=r["value"] or "",
                       verdict=r["verdict"] or "", fact_id=r["fact_id"], reason=r["reason"] or "")


def _version(r: sqlite3.Row) -> dict:
    return {"v": r["v"], "parent": r["parent"], "created": r["created"], "label": r["label"] or "",
            "ops": _loads(r["ops"], []), "origin": r["origin"]}


def _in_list(values: list) -> tuple[str, str]:
    """SQL fragment and parameter for `x IN (...)` over any number of values, via json_each."""
    return "(SELECT value FROM json_each(?))", _dumps(list(values))


# --------------------------------------------------------------------------------------------- the store

class VersionConflict(Exception):
    """The current version changed after the caller read it."""

    def __init__(self, current: int):
        super().__init__("The answer changed meanwhile.")
        self.current = current


class AskStore:
    def __init__(self, ask_dir: Path, *, create: bool = False):
        self.dir = Path(ask_dir)
        path = self.dir / "ask.db"
        if create:
            self.dir.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            raise FileNotFoundError("This question's data is no longer available.")
        uri = "file:" + urllib.parse.quote(str(path.resolve())) + ("?mode=rwc" if create else "?mode=rw")
        # Autocommit; writes that need atomicity use _tx() (BEGIN IMMEDIATE).
        self.conn = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._lock = threading.RLock()
        self._seq: int | None = None
        if create:
            self._create()
        else:
            self._upgrade()

    def _create(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        # executescript() commits on its own, so the schema goes in before the first transaction.
        self.conn.executescript(SCHEMA)
        with self._tx() as c:
            if c.execute("SELECT 1 FROM versions WHERE v=1").fetchone() is None:
                c.execute("INSERT INTO versions(v,parent,created,label,ops,origin) VALUES(1,NULL,?,?,?,?)",
                          (_now_iso(), "Answer as first built", "[]", "start"))
            for key, value in (("current_v", 1), ("rows_rev", 0), ("round", 0), ("created", time.time())):
                c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (key, _dumps(value)))
        self._upgrade()

    def schema_version(self) -> int:
        return int(self.conn.execute("PRAGMA user_version").fetchone()[0])

    def _upgrade(self) -> None:
        """Brings an older ask.db up to SCHEMA_VERSION (a new one is version 0 here too, and takes every step).
        A database newer than this program is left as it is."""
        if self.schema_version() >= SCHEMA_VERSION:
            return
        with self._tx() as c:
            version = int(c.execute("PRAGMA user_version").fetchone()[0])   # again: another process may be first
            version = max(0, version)       # a negative version (set by hand) is read as the oldest one
            while version < SCHEMA_VERSION:
                MIGRATIONS[version](c)
                version += 1
            c.execute(f"PRAGMA user_version={int(version)}")

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "AskStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    # ------------------------------------------------------------------ meta
    def get(self, key: str, default=None):
        r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return default if r is None else _loads(r["value"], default)

    def put(self, key: str, value) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, _dumps(value)))

    def _put_many(self, c: sqlite3.Connection, values: dict) -> None:
        c.executemany("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                      [(k, _dumps(v)) for k, v in values.items()])

    def said(self, label: str) -> str:
        """A state line as it is said: state.json and events.jsonl hold it with counts only ("3 emails matched,
        but none was left to read"); the same line naming what was searched for ("3 emails mention Java, ...") is
        kept here as label_words, used while state.json still holds that line."""
        words = self.get("label_words")
        if label and isinstance(words, dict) and words.get("label") == label and words.get("text"):
            return str(words["text"])
        return label

    def plan(self) -> Plan | None:
        data = self.get("plan")
        return Plan.from_dict(data) if isinstance(data, dict) else None

    def save_plan(self, plan: Plan) -> None:
        """Stores the plan, and copies route, row kind and columns into their own meta keys."""
        with self._tx() as c:
            self._put_many(c, {"plan": plan.to_dict(), "route": plan.route, "row_kind": plan.row_kind,
                               "columns": plan.columns})

    # ------------------------------------------------------------------ stages and piles
    def save_stage(self, n: int, name: str, label: str, count: int, note: str | None = None) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO stages(n,name,label,count,note) VALUES(?,?,?,?,?)",
                              (n, name, label, int(count), note))

    def save_pile(self, name: str, label: str, count: int, sample: list[int]) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO piles(name,label,count,sample) VALUES(?,?,?,?)",
                              (name, label, int(count), _dumps(list(sample)[:20])))

    def stages(self) -> list[dict]:
        return [{"n": r["n"], "name": r["name"], "label": r["label"], "count": r["count"], "note": r["note"]}
                for r in self.conn.execute("SELECT * FROM stages ORDER BY n")]

    def piles(self) -> list[dict]:
        return [{"name": r["name"], "label": r["label"], "count": r["count"], "sample": _loads(r["sample"], [])}
                for r in self.conn.execute("SELECT * FROM piles ORDER BY count DESC, name")]

    # ------------------------------------------------------------------ ranked conversations
    def save_ranked(self, ranked: list[Ranked]) -> None:
        with self._tx() as c:
            c.executemany(
                """INSERT OR IGNORE INTO ranked(conv,rank,score,match,item_ids,cids,title,first_date,last_date,status)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                [(r.conv, r.rank, r.score, r.match, _dumps(r.item_ids), _dumps(r.cids), r.title, r.first_date,
                  r.last_date, r.status) for r in ranked])

    def ranked(self, status: str | None = None, limit: int | None = None) -> list[Ranked]:
        sql, args = "SELECT * FROM ranked", []
        if status is not None:
            sql += " WHERE status=?"
            args.append(status)
        sql += " ORDER BY rank, conv"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [_ranked(r) for r in self.conn.execute(sql, args)]

    def set_ranked_status(self, convs: list[str], status: str) -> None:
        if not convs:
            return
        frag, arg = _in_list(convs)
        with self._lock:
            self.conn.execute(f"UPDATE ranked SET status=? WHERE conv IN {frag}", (status, arg))

    def ranked_counts(self) -> dict:
        """{"queued","unit","over_cap","all"} counts of ranked conversations."""
        out = {"queued": 0, "unit": 0, "over_cap": 0}
        for r in self.conn.execute("SELECT status, COUNT(*) n FROM ranked GROUP BY status"):
            out[r["status"]] = r["n"]
        out["all"] = sum(out.values())
        return out

    def max_rank(self) -> int:
        r = self.conn.execute("SELECT MAX(rank) FROM ranked").fetchone()
        return int(r[0] or 0)

    def conv_progress(self) -> dict:
        """Ranked conversations turned into units: {"done"} = none of their units is still unread,
        {"read"} = all of their units were read, {"failed"} = at least one unit could not be read."""
        q = """SELECT COUNT(*) FROM ranked r WHERE r.status='unit' AND NOT EXISTS
               (SELECT 1 FROM units u WHERE u.conv = r.conv AND u.status IN ({}))"""
        done = self.conn.execute(q.format("'unread'")).fetchone()[0]
        read = self.conn.execute(q.format("'unread','failed'")).fetchone()[0]
        failed = self.conn.execute("""SELECT COUNT(*) FROM ranked r WHERE r.status='unit' AND EXISTS
                                      (SELECT 1 FROM units u WHERE u.conv = r.conv AND u.status='failed')""").fetchone()[0]
        return {"done": done, "read": read, "failed": failed}

    def clear_search(self) -> None:
        """Removes what a search step saved, so an interrupted search can run again from the start."""
        with self._tx() as c:
            for table in ("ranked", "links", "stages", "piles"):
                c.execute(f"DELETE FROM {table}")
            c.execute("DELETE FROM facts WHERE task_id = 0 AND origin IN ('resume','subject')")

    # ------------------------------------------------------------------ units and blocks
    def add_units(self, units: list[Unit], blocks: list[Block], metas: list[ItemMeta]) -> None:
        with self._tx() as c:
            c.executemany(
                """INSERT INTO units(unit_id,conv,part,rank,item_ids,blobs,est_tokens,multi_candidate,cids,match,
                   title,first_date,last_date,text_sha,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [(u.unit_id, u.conv, u.part, u.rank, _dumps(u.item_ids), _dumps(u.blobs), u.est_tokens,
                  int(u.multi_candidate), _dumps(u.cids), u.match, u.title, u.first_date, u.last_date, u.text_sha,
                  u.status) for u in units])
            c.executemany("INSERT INTO blocks(block_id,unit_id,item_id,blob,kind,seq,text) VALUES(?,?,?,?,?,?,?)",
                          [(b.block_id, b.unit_id, b.item_id, b.blob, b.kind, b.seq, b.text) for b in blocks])
            self._insert_metas(c, metas)

    def units(self, status: str | None = None) -> list[Unit]:
        sql, args = "SELECT * FROM units", []
        if status is not None:
            sql += " WHERE status=?"
            args.append(status)
        sql += " ORDER BY rank, CAST(substr(unit_id, 2) AS INTEGER)"
        return [_unit(r) for r in self.conn.execute(sql, args)]

    def units_by_id(self, unit_ids: list[str]) -> list[Unit]:
        """The given units, in the order given (unknown ids are skipped)."""
        if not unit_ids:
            return []
        frag, arg = _in_list(unit_ids)
        found = {r["unit_id"]: _unit(r) for r in self.conn.execute(f"SELECT * FROM units WHERE unit_id IN {frag}",
                                                                   (arg,))}
        return [found[u] for u in unit_ids if u in found]

    def set_unit_status(self, unit_id: str, status: str) -> None:
        with self._lock:
            self.conn.execute("UPDATE units SET status=? WHERE unit_id=?", (status, unit_id))

    def unit_counts(self) -> dict:
        out = {"unread": 0, "read": 0, "failed": 0}
        for r in self.conn.execute("SELECT status, COUNT(*) n FROM units GROUP BY status"):
            out[r["status"]] = r["n"]
        return out

    def blocks(self, unit_id: str) -> list[Block]:
        return [_block(r) for r in self.conn.execute("SELECT * FROM blocks WHERE unit_id=? ORDER BY seq",
                                                     (unit_id,))]

    def block(self, block_id: str) -> Block | None:
        # A repeated B0 header has identical text in every unit it appears in; the first one is returned.
        r = self.conn.execute("SELECT * FROM blocks WHERE block_id=? ORDER BY rowid LIMIT 1", (block_id,)).fetchone()
        return _block(r) if r else None

    def next_ids(self) -> dict:
        """The next free unit, email and attachment numbers: {"unit","e","a"} (all start at 1)."""
        unit = self.conn.execute("SELECT MAX(CAST(substr(unit_id, 2) AS INTEGER)) FROM units").fetchone()[0]
        e = self.conn.execute(
            """SELECT MAX(CAST(substr(block_id, 2, instr(block_id, '.') - 2) AS INTEGER)) FROM blocks
               WHERE block_id LIKE 'E%'""").fetchone()[0]
        a = self.conn.execute(
            """SELECT MAX(CAST(substr(block_id, 2, instr(block_id, '.') - 2) AS INTEGER)) FROM blocks
               WHERE block_id LIKE 'A%'""").fetchone()[0]
        return {"unit": int(unit or 0) + 1, "e": int(e or 0) + 1, "a": int(a or 0) + 1}

    def blocks_of_kind(self, kinds: tuple[str, ...]) -> list[Block]:
        """Every stored block of these kinds (askjob rebuilds units' `sent` set from them)."""
        frag, arg = _in_list(list(kinds))
        return [_block(r) for r in self.conn.execute(f"SELECT * FROM blocks WHERE kind IN {frag} ORDER BY rowid",
                                                     (arg,))]

    # ------------------------------------------------------------------ item metadata and links
    @staticmethod
    def _insert_metas(c: sqlite3.Connection, metas: list[ItemMeta]) -> None:
        c.executemany(
            """INSERT OR REPLACE INTO items_meta(item_id,date,sender,recipients,subject,folder,att_names)
               VALUES(?,?,?,?,?,?,?)""",
            [(m.item_id, m.date, m.sender, m.recipients, m.subject, m.folder, m.att_names) for m in metas])

    def add_items_meta(self, metas: list[ItemMeta]) -> None:
        if metas:
            with self._tx() as c:
                self._insert_metas(c, metas)

    def items_meta(self, ids: list[int]) -> dict[int, ItemMeta]:
        if not ids:
            return {}
        frag, arg = _in_list([int(i) for i in ids])
        return {r["item_id"]: _meta(r) for r in self.conn.execute(
            f"SELECT * FROM items_meta WHERE item_id IN {frag}", (arg,))}

    def add_links(self, links: list[Link]) -> None:
        if not links:
            return
        with self._tx() as c:
            c.executemany(
                """INSERT INTO links(cid,name,name_key,emails,phones,family,label,item_id,blob,how,quote)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                [(k.cid, k.name, k.name_key, _dumps(k.emails), _dumps(k.phones), k.family, k.label, k.item_id,
                  k.blob, k.how, k.quote) for k in links])

    def links(self) -> list[Link]:
        return [_link(r) for r in self.conn.execute("SELECT * FROM links ORDER BY n")]

    # ------------------------------------------------------------------ tasks
    def add_task(self, kind: str, unit_ids: list[str], fields: list[str], payload: dict, priority: int) -> int:
        with self._tx() as c:
            round_ = _loads((c.execute("SELECT value FROM meta WHERE key='round'").fetchone() or [None])[0], 0)
            cur = c.execute(
                """INSERT INTO tasks(kind,unit_ids,fields,payload,priority,status,attempts,round,note,created)
                   VALUES(?,?,?,?,?,'pending',0,?,NULL,?)""",
                (kind, _dumps(list(unit_ids)), _dumps(list(fields)), _dumps(payload or {}), int(priority),
                 int(round_ or 0), _now_iso()))
            return int(cur.lastrowid)

    def next_task(self) -> Task | None:
        with self._tx() as c:
            r = c.execute("""SELECT * FROM tasks WHERE status='pending' ORDER BY priority, task_id LIMIT 1""").fetchone()
            if r is None:
                return None
            c.execute("UPDATE tasks SET status='running', attempts=attempts+1 WHERE task_id=?", (r["task_id"],))
            r = c.execute("SELECT * FROM tasks WHERE task_id=?", (r["task_id"],)).fetchone()
            return _task(r)

    def task(self, task_id: int) -> Task | None:
        r = self.conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        return _task(r) if r else None

    def tasks(self, status: str | None = None, kinds: tuple[str, ...] | None = None) -> list[Task]:
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
        if status is not None:
            sql += " AND status=?"
            args.append(status)
        if kinds:
            frag, arg = _in_list(list(kinds))
            sql += f" AND kind IN {frag}"
            args.append(arg)
        return [_task(r) for r in self.conn.execute(sql + " ORDER BY priority, task_id", args)]

    def finish_task(self, task_id: int, status: str, note: str | None = None) -> None:
        with self._lock:
            self.conn.execute("UPDATE tasks SET status=?, note=COALESCE(?, note) WHERE task_id=?",
                              (status, note, task_id))

    def requeue_task(self, task_id: int) -> None:
        """A task interrupted by a pause, a stop or the deadline goes back to pending without the attempt
        counting against it (it was never answered)."""
        with self._lock:
            self.conn.execute("""UPDATE tasks SET status='pending', attempts=MAX(0, attempts-1)
                                 WHERE task_id=? AND status='running'""", (task_id,))

    def reset_running(self) -> None:
        """Tasks a paused, crashed or failed round left running go back to pending, or are retired after
        MAX_TASK_ATTEMPTS. In a stopped ask a running extract task is held instead, its attempts kept: Stop holds
        only pending tasks, and Continue's release_held gives it back."""
        with self._tx() as c:
            c.execute(f"""UPDATE tasks SET status='failed', note=COALESCE(note, 'gave up after {MAX_TASK_ATTEMPTS} tries')
                          WHERE status='running' AND attempts>?""", (MAX_TASK_ATTEMPTS,))
            if _loads((c.execute("SELECT value FROM meta WHERE key='stopped'").fetchone() or [None])[0], False):
                c.execute("UPDATE tasks SET status='held' WHERE status='running' AND kind='extract'")
            c.execute("UPDATE tasks SET status='pending' WHERE status='running'")

    def hold_pending(self, kinds: tuple[str, ...] = ("extract",)) -> int:
        frag, arg = _in_list(list(kinds))
        with self._lock:
            return self.conn.execute(f"UPDATE tasks SET status='held' WHERE status='pending' AND kind IN {frag}",
                                     (arg,)).rowcount

    def release_held(self) -> int:
        with self._lock:
            return self.conn.execute("UPDATE tasks SET status='pending' WHERE status='held'").rowcount

    def pending_count(self, kinds: tuple[str, ...] | None = None) -> int:
        if kinds is None:
            return self.conn.execute("SELECT COUNT(*) FROM tasks WHERE status='pending'").fetchone()[0]
        frag, arg = _in_list(list(kinds))
        return self.conn.execute(f"SELECT COUNT(*) FROM tasks WHERE status='pending' AND kind IN {frag}",
                                 (arg,)).fetchone()[0]

    # ------------------------------------------------------------------ facts
    def add_facts(self, facts: list[Fact]) -> list[int]:
        ids: list[int] = []
        if not facts:
            return ids
        created = _now_iso()
        with self._tx() as c:
            for f in facts:
                cur = c.execute(
                    """INSERT INTO facts(task_id,unit_id,grp,row_key,about,field,value,value_norm,cite,block_id,
                       item_id,blob,quote,q_start,q_end,verdict,origin,round,created,note)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (f.task_id, f.unit_id, f.grp, f.row_key, f.about, f.field, f.value, f.value_norm, f.cite,
                     f.block_id, f.item_id, f.blob, f.quote, f.q_start, f.q_end, f.verdict, f.origin, f.round,
                     created, f.note))
                f.fact_id = int(cur.lastrowid)
                ids.append(f.fact_id)
        return ids

    def facts(self, *, verdicts: tuple[str, ...] | None = None, ids: list[int] | None = None) -> list[Fact]:
        sql, args = "SELECT * FROM facts WHERE 1=1", []
        if verdicts is not None:
            frag, arg = _in_list(list(verdicts))
            sql += f" AND verdict IN {frag}"
            args.append(arg)
        if ids is not None:
            frag, arg = _in_list([int(i) for i in ids])
            sql += f" AND fact_id IN {frag}"
            args.append(arg)
        return [_fact(r) for r in self.conn.execute(sql + " ORDER BY fact_id", args)]

    # ------------------------------------------------------------------ rows and review
    def replace_rows(self, rows: list[Row], review: list[ReviewEntry]) -> int:
        with self._tx() as c:
            c.execute("DELETE FROM rows")
            c.execute("DELETE FROM review")
            c.executemany("INSERT INTO rows(row_id,row_key,anchored,info) VALUES(?,?,?,?)",
                          [(r.row_id, r.row_key, int(bool(r.anchored)), _dumps(r.info)) for r in rows])
            c.executemany("INSERT INTO review(row_id,about,field,value,verdict,fact_id,reason) VALUES(?,?,?,?,?,?,?)",
                          [(e.row_id, e.about, e.field, e.value, e.verdict, e.fact_id, e.reason) for e in review])
            rev = int(_loads((c.execute("SELECT value FROM meta WHERE key='rows_rev'").fetchone() or ["0"])[0], 0)) + 1
            self._put_many(c, {"rows_rev": rev})
            return rev

    def rows(self) -> list[Row]:
        return [Row(row_id=r["row_id"], row_key=r["row_key"] or "", anchored=bool(r["anchored"]),
                    info=_loads(r["info"], {})) for r in self.conn.execute("SELECT * FROM rows ORDER BY row_id")]

    def review(self) -> list[ReviewEntry]:
        return [_review(r) for r in self.conn.execute("SELECT * FROM review ORDER BY n")]

    def row_id_for(self, keys: list[str]) -> int:
        return self.row_ids_for([keys])[0]

    def row_ids_for(self, key_lists: list[list[str]]) -> list[int]:
        """row_id_for() for many rows in one transaction (a 20,000-row directory)."""
        out: list[int] = []
        with self._tx() as c:
            top = c.execute("SELECT MAX(row_id) FROM row_ids").fetchone()[0] or 0
            for keys in key_lists:
                row_id = None
                for k in keys:
                    r = c.execute("SELECT row_id FROM row_ids WHERE key=?", (k,)).fetchone()
                    if r is not None:
                        row_id = r[0]
                        break
                if row_id is None:
                    top += 1
                    row_id = top
                c.executemany("INSERT OR REPLACE INTO row_ids(key,row_id) VALUES(?,?)", [(k, row_id) for k in keys])
                out.append(int(row_id))
        return out

    # ------------------------------------------------------------------ versions
    def add_version(self, parent: int, label: str, ops: list[dict], origin: str, *,
                    expect_current: int | None = None) -> int:
        """Add a version and make it current. With expect_current, only if the current version is still that one
        (checked in the same write transaction); otherwise VersionConflict, so a change made meanwhile by the
        other process is never silently dropped."""
        with self._tx() as c:
            if expect_current is not None:
                row = c.execute("SELECT value FROM meta WHERE key='current_v'").fetchone()
                now = _as_v(_loads(row[0], 1)) if row else 1
                if now != int(expect_current):
                    raise VersionConflict(now)
            cur = c.execute("INSERT INTO versions(parent,created,label,ops,origin) VALUES(?,?,?,?,?)",
                            (int(parent), _now_iso(), label, _dumps(ops), origin))
            v = int(cur.lastrowid)
            self._put_many(c, {"current_v": v})
            return v

    def versions(self) -> list[dict]:
        return [_version(r) for r in self.conn.execute("SELECT * FROM versions ORDER BY v")]

    def version(self, v: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM versions WHERE v=?", (int(v),)).fetchone()
        return _version(r) if r else None

    def chain(self, v: int) -> list[dict]:
        by_v = {d["v"]: d for d in self.versions()}
        out: list[dict] = []
        seen: set[int] = set()
        cur = by_v.get(int(v))
        while cur is not None and cur["v"] not in seen:
            seen.add(cur["v"])
            out.append(cur)
            cur = by_v.get(cur["parent"]) if cur["parent"] is not None else None
        return list(reversed(out))

    def current_v(self) -> int:
        return _as_v(self.get("current_v", 1))

    def set_current(self, v: int) -> None:
        self.put("current_v", int(v))

    # ------------------------------------------------------------------ AI usage (counts only)
    def add_usage(self, purpose: str, model: str, usage, ms: int, status: str, round_: int) -> None:
        def n(name: str) -> int:
            return int(getattr(usage, name, 0) or 0) if usage is not None else 0
        with self._lock:
            self.conn.execute(
                """INSERT INTO usage(purpose,model,prompt,completion,reasoning,cached,ms,status,round,created)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (purpose, model, n("prompt"), n("completion"), n("reasoning"), n("cached"), int(ms or 0), status,
                 int(round_ or 0), _now_iso()))

    def call_seconds(self, purpose: str, *, least: int = 3) -> float | None:
        """Mean seconds of this ask's answered AI calls for `purpose`, or None with fewer than `least`."""
        r = self.conn.execute("SELECT COUNT(*) n, AVG(ms) ms FROM usage WHERE purpose=? AND status='ok' AND ms>0",
                              (purpose,)).fetchone()
        if r is None or int(r["n"] or 0) < least or r["ms"] is None:
            return None
        return float(r["ms"]) / 1000.0

    def usage_totals(self) -> dict:
        frag, arg = _in_list(list(_SPENT_STATUSES))
        r = self.conn.execute(
            f"""SELECT COUNT(*) requests, COALESCE(SUM(prompt),0) prompt, COALESCE(SUM(completion),0) completion,
                       COALESCE(SUM(reasoning),0) reasoning, COALESCE(SUM(cached),0) cached,
                       COALESCE(SUM(ms),0) ms
                FROM usage WHERE status IN {frag}""", (arg,)).fetchone()
        by_purpose = {p["purpose"]: p["n"] for p in self.conn.execute(
            f"SELECT purpose, COUNT(*) n FROM usage WHERE status IN {frag} GROUP BY purpose", (arg,))}
        return {"requests": r["requests"], "tokens": r["prompt"] + r["completion"],
                "counted": max(0, r["prompt"] - r["cached"]) + r["completion"], "prompt": r["prompt"],
                "completion": r["completion"], "reasoning": r["reasoning"], "cached": r["cached"], "ms": r["ms"],
                "by_purpose": by_purpose, "model": self._last_model()}

    # ------------------------------------------------------------------ the chat about this question
    def add_chat(self, text: str, reply: str = "", state: str = "done", *, fmt: str | None = None,
                 task_id: int | None = None, rows: int | None = None, plan: Plan | None = None,
                 within: list[int] | None = None) -> int:
        """Keeps one typed message and its reply (the oldest go once there are CHAT_MAX). plan: the list of
        emails a "new" message asks for, read without the AI (it is asked with that plan). within: only these
        emails (ids), the ones of the list shown when it was changed ("how many of those are from 2024?" after
        "only those with attachments")."""
        if state not in CHAT_STATES:
            raise ValueError(state)
        kept = None
        if plan is not None:
            kept = plan.to_dict()
            if within is not None:
                kept["_within"] = sorted({int(i) for i in within})
        with self._tx() as c:
            c.execute(CHAT_SCHEMA)                # questions made before the chat was kept have no table yet
            cur = c.execute("INSERT INTO chat(created,text,reply,state,fmt,task_id,rows,plan) VALUES(?,?,?,?,?,?,?,?)",
                            (_now_iso(), str(text)[:1000], str(reply or "")[:1000], state, fmt, task_id, rows,
                             json.dumps(kept) if kept is not None else None))
            c.execute("DELETE FROM chat WHERE n <= (SELECT MAX(n) FROM chat) - ?", (CHAT_MAX,))
            return int(cur.lastrowid)

    def finish_chat(self, task_id: int, reply: str, state: str = "done", *, rows: int | None = None,
                    fmt: str | None = None) -> None:
        """The reply to a message the AI worked on (its task), once that work is over. fmt: the file it asked
        for (state "file")."""
        if state not in CHAT_STATES:
            raise ValueError(state)
        with self._tx() as c:
            c.execute(CHAT_SCHEMA)
            c.execute("UPDATE chat SET reply=?, state=?, rows=COALESCE(?, rows), fmt=COALESCE(?, fmt) "
                      "WHERE task_id=? AND state='working'",
                      (str(reply or "")[:1000], state, rows, fmt, int(task_id)))

    def end_refines(self, reply: str, *, before: str | None = None) -> int:
        """Typed changes the AI will not make now (the work on this answer ended): their tasks fail and their
        messages get `reply`, instead of "Working on it…" for ever. before: only messages typed before this
        time (ISO), so one just typed and not queued yet is left alone. Returns how many messages were closed."""
        with self._tx() as c:
            c.execute(CHAT_SCHEMA)
            rows = c.execute("SELECT n, task_id FROM chat WHERE state='working' AND (? IS NULL OR created < ?)",
                             (before, before)).fetchall()
        # a closed message's task fails with it, whatever its kind (a typed change or "read more"), so it never
        # runs later behind a message that says it was not made, nor blocks the next one as "still working"
        ids = {int(r["task_id"]) for r in rows if r["task_id"] is not None}
        if before is None:
            ids |= {t.task_id for status in ("pending", "running")
                    for t in self.tasks(status=status, kinds=CHAT_TASK_KINDS)}
        for task_id in ids:
            t = self.task(task_id)
            if t is not None and t.status in ("pending", "running"):
                self.finish_task(task_id, "failed", "round ended")
        with self._tx() as c:
            for r in rows:
                c.execute("UPDATE chat SET reply=?, state='error' WHERE n=? AND state='working'",
                          (str(reply or "")[:1000], r["n"]))
        return len(rows)

    def chat(self) -> list[dict]:
        try:
            rows = self.conn.execute("SELECT n, created, text, reply, state, fmt, rows, ask FROM chat "
                                     "ORDER BY n").fetchall()
        except sqlite3.OperationalError:          # no table: nothing was typed after the answer
            return []
        return [dict(r) for r in rows]

    def chat_entry(self, n: int) -> dict | None:
        """One message, with the plan it was read as (chat() leaves plans out)."""
        try:
            r = self.conn.execute("SELECT n, created, text, reply, state, fmt, rows, ask, plan FROM chat WHERE n=?",
                                  (int(n),)).fetchone()
        except sqlite3.OperationalError:
            return None
        if r is None:
            return None
        out = dict(r)
        out["within"] = None
        try:
            data = json.loads(out["plan"]) if out.get("plan") else None
            out["plan"] = Plan.from_dict(data) if data else None
            if isinstance(data, dict) and isinstance(data.get("_within"), list):
                out["within"] = [int(i) for i in data["_within"]]
        except (ValueError, TypeError, KeyError):
            out["plan"] = None
        return out

    def chat_of_task(self, task_id: int) -> int | None:
        """The number of the typed message a task answers (None for work no message asked for)."""
        try:
            r = self.conn.execute("SELECT n FROM chat WHERE task_id=? ORDER BY n DESC LIMIT 1",
                                  (int(task_id),)).fetchone()
        except sqlite3.OperationalError:          # no table: nothing was typed after the answer
            return None
        return int(r[0]) if r else None

    def chat_asked(self, n: int, aid: str) -> bool:
        """A "new" message was asked as question `aid`; False when it was asked already (by another tab)."""
        with self._tx() as c:
            c.execute(CHAT_SCHEMA)
            cur = c.execute("UPDATE chat SET state='asked', ask=? WHERE n=? AND state='new'", (str(aid), int(n)))
            return cur.rowcount == 1

    def _last_model(self) -> str:
        r = self.conn.execute("SELECT model FROM usage WHERE model<>'' ORDER BY n DESC LIMIT 1").fetchone()
        return r[0] if r else ""

    # ------------------------------------------------------------------ events and state (holder only)
    def event(self, type_: str, **data) -> int:
        """Appends one event to events.jsonl and returns its seq (= its line number, from 1)."""
        path = self.dir / "events.jsonl"
        with self._lock:
            if self._seq is None:
                self._seq = _count_lines(path)
            self._seq += 1
            line = _dumps({"seq": self._seq, "t": round(time.time(), 3), "type": type_, **data}) + "\n"
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
            return self._seq

    @staticmethod
    def events_after(ask_dir: Path, after: int, limit: int = 200) -> tuple[list[dict], int]:
        """Events with seq > after (at most `limit`), and the seq to pass as `after` next time.

        `after` stays a line count (the page's cursor), but the file is read from the byte offset where line
        `after` ends, remembered from earlier polls (_EVENT_OFFSETS): a poll reads only the new events, not the
        whole file again."""
        path = Path(ask_dir) / "events.jsonl"
        after = max(0, int(after))
        try:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                line, offset = _event_offset(path, st, after)
                f.seek(offset)
                while line < after:              # from the nearest known line to the asked one
                    chunk = f.readline()
                    if not chunk.endswith(b"\n"):
                        return [], after         # fewer lines than the page has seen (or one being written)
                    line += 1
                    offset += len(chunk)
                events: list[dict] = []
                last = after
                while len(events) < limit:
                    chunk = f.readline()
                    if not chunk.endswith(b"\n"):
                        break                    # the end, or an unfinished last line: read it next time
                    offset += len(chunk)
                    last += 1
                    try:
                        ev = json.loads(chunk.decode("utf-8", errors="replace"))
                    except ValueError:
                        continue
                    if isinstance(ev, dict):
                        ev["seq"] = last
                        events.append(ev)
                _remember_offset(path, st, last, offset)
                return events, last
        except OSError:              # no events yet, or the ask is gone
            return [], after

    @staticmethod
    def read_state(ask_dir: Path) -> dict:
        path = Path(ask_dir) / "state.json"
        for i in range(3):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except FileNotFoundError:
                return {}
            except PermissionError:          # Windows: being replaced right now
                time.sleep(0.02 * (i + 1))
            except (OSError, ValueError):
                return {}
        return {}

    @staticmethod
    def write_state(ask_dir: Path, **fields) -> None:
        """Merges `fields` into state.json and sets `updated`. Atomic (temp file + os.replace); never raises."""
        path = Path(ask_dir) / "state.json"
        data = AskStore.read_state(ask_dir)
        data.update(fields)
        data["updated"] = time.time()
        tmp = path.with_name(f"state.json.{os.getpid()}.{threading.get_ident()}.tmp")
        for i in range(3):
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
                return
            except OSError:
                time.sleep(0.05 * (i + 1))
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


# Where line n of an events.jsonl ends, per file: {path: (file id, {n: byte offset})}. Each poller's cursor is a
# line count; the offsets of the last few cursors are kept, so the next poll seeks straight to its new events.
_EVENT_OFFSETS: dict[str, tuple[tuple, dict[int, int]]] = {}
_EVENT_OFFSETS_LOCK = threading.Lock()
_EVENT_FILES_MAX = 256
_EVENT_CURSORS_MAX = 16


def _event_offset(path: Path, st: os.stat_result, after: int) -> tuple[int, int]:
    """(line, byte offset) of the nearest known line end at or before line `after`; (0, 0) when none is known.
    A known offset is used only while the file is the same one (inode) and still that long."""
    with _EVENT_OFFSETS_LOCK:
        hit = _EVENT_OFFSETS.get(str(path))
        if hit is None or hit[0] != (st.st_dev, st.st_ino):
            return 0, 0
        known = [(n, off) for n, off in hit[1].items() if n <= after and off <= st.st_size]
    return max(known) if known else (0, 0)


def _remember_offset(path: Path, st: os.stat_result, line: int, offset: int) -> None:
    if line <= 0:
        return
    key, ident = str(path), (st.st_dev, st.st_ino)
    with _EVENT_OFFSETS_LOCK:
        hit = _EVENT_OFFSETS.get(key)
        if hit is None or hit[0] != ident:
            if len(_EVENT_OFFSETS) >= _EVENT_FILES_MAX:
                _EVENT_OFFSETS.pop(next(iter(_EVENT_OFFSETS)))     # the oldest file
            hit = _EVENT_OFFSETS[key] = (ident, {})
        offsets = hit[1]
        offsets.pop(line, None)
        offsets[line] = offset                                       # newest last
        while len(offsets) > _EVENT_CURSORS_MAX:
            offsets.pop(next(iter(offsets)))


def _count_lines(path: Path) -> int:
    """Lines in events.jsonl. A torn last line (a crash mid-write) is finished with a newline so the next
    event starts on its own line; it still counts as a line, so seq always equals the line number."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return 0
    if data and not data.endswith(b"\n"):
        with open(path, "ab") as f:
            f.write(b"\n")
        return data.count(b"\n") + 1
    return data.count(b"\n")
