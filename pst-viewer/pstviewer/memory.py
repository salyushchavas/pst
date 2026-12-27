"""The session's memory (stage 2b): what the assistant learned or computed, persisted by code the moment it is known,
exactly, and reused by later steps, asks and chats. The AI provider is never the memory: every request is built from
these stores (stage 6 wires them in), and no layer is a lossy summary standing in for the source.

Layers (L0 raw data, L1 the index and L2 result sets exist elsewhere: mail.db, index.db, workspace.py):
- L3 entities and facts, SESSION-WIDE, in `<session>/memory/memory.db` (never in a chat's workspace):
  - an entity is (kind, canonical name, aliases); kind and names are free text, resolved by exact key only
    (text_key: case, width and spacing ignored; punctuation kept), never fuzzily;
  - a fact is (subject entity, attribute, value, type, unit, confidence) with its EVIDENCE: source refs in the
    workspace convention (e:<email>, f:<file>, s:<file>:<tab>:<table>:<row>) or a chat's result set + row + column,
    or another (asserted) fact, each with the exact quote or cell and the source's own date. Four times per fact:
    observed_at (from the source), valid_from / valid_to (only when the source states them), learned_at, updated_at;
  - origin asserted (read from a source) or derived (inferred or computed); status asserted | derived | superseded |
    forgotten;
  - typed relations between facts: updates (the newer one supersedes the older: status superseded, nothing deleted),
    extends (adds detail), derives (a derived fact from its inputs). A derived fact is never evidence for another
    fact, and never the input of a derived one;
  - contradictions (same subject and attribute, different values, overlapping validity) are kept side by side, each
    with its evidence; nothing resolves them silently;
  - exact-key dedup: the same subject + attribute + value (+ unit, stated validity, origin) is one fact; writing it
    again merges its evidence (the same evidence is kept once).
- L4 notes, SESSION-WIDE (or private to one chat when they cover that chat's turns or results): text an AI batch
  wrote (map notes, compacted turns), linked to the sources it covers with their content hashes and keyed by
  (prompt hash, source content hash): reading an unchanged source with the same instruction again reuses the note,
  and a note whose source changed is stale (never shown). A note is never the only copy: its sources stay the truth.
- L5 calculations, L6 working memory and L7 verbatim turns are per chat, in its workspace (chatmemory.py).
- recall(): FTS5/BM25 over facts (with their evidence quotes, so a fact finds its source), entity names and aliases,
  notes, and for one chat its turns, calculations and result-set catalog. User text never reaches FTS5 as syntax
  (fts_query quotes every word). memory_brief(): a bounded two-part text (static: the dataset and this chat's result
  sets; dynamic: recent turns and what recall finds for the message), every line carrying the ids to fetch exact rows.
- forget(): by exact id only (soft delete: status forgotten, out of recall and the brief, evidence kept).

Writes. A Batch collects entities, facts, relations and notes; submit() applies it in ONE short transaction (BEGIN
IMMEDIATE, synchronous FULL): durable when it returns, all or nothing, and idempotent (a batch id already applied with
the same content is not applied again; and re-applying writes no duplicate anyway, by the exact keys). IngestQueue is
the queue for producers that must not wait: put() stores the batch durably in the inbox and returns, one writer
thread applies batches in order, and an inbox left pending by a crash is applied by drain() (any later open).
Several asks of one session write at once: WAL, a busy timeout, short transactions. Reads never take the write
lock: opening a file that is set up only reads it, and a reader's own upkeep (the dataset cache, applying pending
inbox batches, the chat's lazy search index, finishing recorded clean-ups) is skipped when the file is busy.

Lifecycle: the memory folder is inside the session folder, so it is removed with the session; ask_removed() takes an
ask's turns and steps away and, with a chat's last ask, everything known only from that chat (a clean-up that
meets a busy file is recorded and finished at the next open, never dropped). Sizes are bounded by
caps that refuse with a clear message, never by cutting silently. Nothing here names a domain: kinds, attributes and
note kinds are the caller's free text. Logs carry counts and ids, never text."""

from __future__ import annotations

import calendar
import datetime as _dt
import json
import logging
import math
import queue as _queue
import re
import shutil
import sqlite3
import threading
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import indexdb, llm, workspace
from .chatmemory import (_SLOT as CHAT_SLOT, ChatMemory, MemoryBusy, MemoryFull, MemoryStoreError, _connect,
                         _transaction, content_hash, disk_room, drop_shadows, ensure_schema, fts_query,
                         main_tables, mark_pending, now_iso, open_schema, pending_dir, query_words, sha, text_key,
                         utf8_text)

log = logging.getLogger("pstviewer.memory")

MEMORY_DIR = "memory"
MEMORY_FILE = "memory.db"
MEMORY_VERSION = 2                   # 2: entities.chat (where an entity was learned), facts.unit_key
CLEANUP_WAIT_MS = 2_000              # how long deleting an ask waits for a busy memory file before deferring

MAX_MEMORY_BYTES = 4 * 1024 ** 3     # the session memory file (with its WAL); past it writes are refused
MAX_BATCH_OPS = 100_000              # entities + facts + relations + notes in one batch
MAX_BATCH_BYTES = 64 * 1024 ** 2     # a batch as JSON
MAX_KIND = 100
MAX_NAME = 1_000                     # an entity name or alias
MAX_ALIASES = 1_000                  # aliases of one entity
MAX_ATTRIBUTE = 300
MAX_VALUE_CHARS = 100_000
MAX_UNIT = 100
MAX_QUOTE_CHARS = 100_000            # an exact quote or cell kept as evidence (refused past it, never cut)
MAX_EVIDENCE_ITEMS = 10_000          # evidence items given with one fact in one write
MAX_EVIDENCE_PER_FACT = 10_000       # kept whole per fact; more are kept as source refs only (evidence_over),
                                     # counted in evidence_more and said ("+N more"), never dropped
MAX_NOTE_CHARS = 1_000_000
MAX_NOTE_SOURCES = 100_000
MAX_NOTE_LABEL = 300                 # a note's kind and title
FTS_CHARS = 20_000                   # text of one fact / entity / note put in the search index
FTS_QUOTES = 3                       # evidence quotes of a fact indexed with it

BRIEF_TOKENS = 1_500                 # default token budget of memory_brief
NO_PROOF = "'s own earlier words, to be looked up again"      # beside an earlier answer: it proves nothing it says
MIN_BRIEF_TOKENS = 120
BRIEF_LINE = 360                     # characters of one brief line
RECALL_LIMIT = 20
MAX_RECALL = 500

ORIGINS = ("asserted", "derived")
STATUSES = ("asserted", "derived", "superseded", "forgotten")
ACTIVE = ("asserted", "derived")
RELATIONS = ("updates", "extends", "derives")
LAYERS = ("result", "calc", "fact", "entity", "turn", "note")
CONFIRMED_AT = 0.5       # a fact below this confidence is shown as NOT CONFIRMED wherever the AI reads it

# recall: verified result sets and calculations first, then facts and entities, then turns, then notes
LAYER_WEIGHT = {"result": 1.6, "calc": 1.5, "fact": 1.4, "entity": 1.3, "turn": 1.0, "note": 0.9}

_TIME = re.compile(r"\d{4}(?:-\d{2}(?:-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?"
                   r"(?:Z|[+-]\d{2}:?\d{2})?)?)?)?\Z")
# ids exactly as the memory prints them: no spaces, no leading zeros, result names in lower case
_MEM_ID = re.compile(r"(fact|entity|note|turn|calc|step):([1-9][0-9]{0,17})\Z|result:([a-z][a-z0-9_]{0,63})\Z")
_NOTE_REF = re.compile(r"(?:result|turn|calc|step|fact|note):[A-Za-z0-9_.:/#-]{1,200}\Z")
_CHAT_REF = ("result:", "turn:", "calc:", "step:")
_RESULT_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  kind_key TEXT NOT NULL,
  name TEXT NOT NULL,
  key TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  chat TEXT NOT NULL DEFAULT '',
  UNIQUE(kind_key, key));
CREATE INDEX IF NOT EXISTS entities_key ON entities(key);
CREATE INDEX IF NOT EXISTS entities_chat ON entities(chat);
CREATE TABLE IF NOT EXISTS aliases(
  entity INTEGER NOT NULL,
  alias TEXT NOT NULL,
  key TEXT NOT NULL,
  type TEXT NOT NULL DEFAULT 'alias',
  added TEXT NOT NULL,
  PRIMARY KEY(entity, key));
CREATE INDEX IF NOT EXISTS aliases_key ON aliases(key);
CREATE TABLE IF NOT EXISTS facts(
  id INTEGER PRIMARY KEY,
  fkey TEXT NOT NULL UNIQUE,
  subject INTEGER NOT NULL,
  attribute TEXT NOT NULL,
  attr_key TEXT NOT NULL,
  value NOT NULL,
  value_key TEXT NOT NULL,
  vtype TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT '',
  unit_key TEXT NOT NULL DEFAULT '',
  confidence REAL,
  origin TEXT NOT NULL,
  status TEXT NOT NULL,
  observed_at TEXT,
  valid_from TEXT,
  valid_to TEXT,
  learned_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  superseded_by INTEGER,
  chat TEXT NOT NULL DEFAULT '',
  ask TEXT NOT NULL DEFAULT '',
  batch TEXT NOT NULL DEFAULT '',
  extractor TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  n_evidence INTEGER NOT NULL DEFAULT 0,
  evidence_more INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS facts_subject ON facts(subject, attr_key);
CREATE INDEX IF NOT EXISTS facts_chat ON facts(chat);
CREATE TABLE IF NOT EXISTS evidence(
  id INTEGER PRIMARY KEY,
  fact INTEGER NOT NULL,
  ekey TEXT NOT NULL,
  ref TEXT NOT NULL DEFAULT '',
  chat TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '',
  result_hash TEXT NOT NULL DEFAULT '',
  row INTEGER,
  col TEXT NOT NULL DEFAULT '',
  of_fact INTEGER,
  quote TEXT,
  observed_at TEXT,
  batch TEXT NOT NULL DEFAULT '',
  added_at TEXT NOT NULL,
  UNIQUE(fact, ekey));
CREATE INDEX IF NOT EXISTS evidence_chat ON evidence(chat);
CREATE INDEX IF NOT EXISTS evidence_ref ON evidence(ref);
CREATE TABLE IF NOT EXISTS evidence_over(
  fact INTEGER NOT NULL,
  ekey TEXT NOT NULL,
  ref TEXT NOT NULL DEFAULT '',
  chat TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '',
  row INTEGER,
  col TEXT NOT NULL DEFAULT '',
  of_fact INTEGER,
  batch TEXT NOT NULL DEFAULT '',
  added_at TEXT NOT NULL,
  PRIMARY KEY(fact, ekey)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS evidence_over_chat ON evidence_over(chat);
CREATE INDEX IF NOT EXISTS evidence_over_of ON evidence_over(of_fact);
CREATE TABLE IF NOT EXISTS fact_chat_fts(
  id INTEGER PRIMARY KEY,
  fact INTEGER NOT NULL,
  chat TEXT NOT NULL,
  UNIQUE(fact, chat));
CREATE TABLE IF NOT EXISTS relations(
  id INTEGER PRIMARY KEY,
  src INTEGER NOT NULL,
  rel TEXT NOT NULL,
  dst INTEGER NOT NULL,
  created TEXT NOT NULL,
  batch TEXT NOT NULL DEFAULT '',
  UNIQUE(src, rel, dst));
CREATE INDEX IF NOT EXISTS relations_dst ON relations(dst, rel);
CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY,
  nkey TEXT NOT NULL UNIQUE,
  prompt_hash TEXT NOT NULL,
  source_hash TEXT NOT NULL,
  refs_key TEXT NOT NULL,
  chat TEXT NOT NULL DEFAULT '',
  ask TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  batch TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS notes_refs ON notes(prompt_hash, refs_key, chat);
CREATE INDEX IF NOT EXISTS notes_chat ON notes(chat);
CREATE TABLE IF NOT EXISTS note_sources(
  note INTEGER NOT NULL,
  ref TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  PRIMARY KEY(note, ref));
CREATE INDEX IF NOT EXISTS note_sources_ref ON note_sources(ref);
CREATE TABLE IF NOT EXISTS inbox(
  batch TEXT PRIMARY KEY,
  digest TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,
  n_ops INTEGER NOT NULL DEFAULT 0,
  chat TEXT NOT NULL DEFAULT '',
  received_at TEXT NOT NULL,
  applied_at TEXT,
  result TEXT,
  error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS inbox_state ON inbox(state, received_at);
CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts USING fts5(body, layer UNINDEXED, oid UNINDEXED, chat UNINDEXED,
  tokenize='unicode61 remove_diacritics 2');
"""
# entities.chat: the chat whose batch first named the entity, '' once a batch of another chat (or of none) uses it
# too: deleting that chat deletes the entity when no fact is left about it (aliases learned there go with it)
# inbox.state: pending (stored, not applied yet) | done (applied; payload cleared, result kept) | failed (refused:
# error says why, payload kept for a look)
# evidence_over: evidence of a fact past MAX_EVIDENCE_PER_FACT, kept as its source (ref, or chat + result + row +
# column, or the fact it rests on) without its quote; facts.evidence_more counts these rows (idempotent: one per ekey)
# fact_chat_fts: a fact's search row for ONE chat (its quotes from that chat's result sets, which are private to it)
# mem_fts rowids are fixed per layer (oid * 4 + slot), so a row is replaced or removed without a lookup; a fact's
# chat rows use fact_chat_fts.id * 4 + 3
_SLOT = {"fact": 0, "entity": 1, "note": 2, "fact_chat": 3}


# ------------------------------------------------------------------------------------------------ records
@dataclass
class Evidence:
    ref: str = ""                   # e:/f:/s: source ref ("" when the evidence is a result row or a fact)
    chat: str = ""                  # with result: the chat whose result set it is
    result: str = ""                # a result-set name of that chat
    result_hash: str = ""           # that result set's content hash when the evidence was taken
    row: int | None = None          # its _row
    column: str = ""
    fact: int | None = None         # an asserted fact this one rests on
    quote: str | None = None        # the exact quote or cell
    observed_at: str | None = None  # the source's own date
    batch: str = ""
    added_at: str = ""

    def label(self) -> str:
        if self.ref:
            return self.ref
        if self.result:
            return f"result:{self.result}" + (f"#{self.row}" if self.row is not None else "")
        if self.fact is not None:
            return f"fact:{self.fact}"
        return ""


@dataclass
class Fact:
    id: int
    subject: int
    subject_kind: str
    subject_name: str
    attribute: str
    value: Any
    vtype: str
    unit: str
    confidence: float | None
    origin: str
    status: str
    observed_at: str | None
    valid_from: str | None
    valid_to: str | None
    learned_at: str
    updated_at: str
    superseded_by: int | None
    chat: str
    ask: str
    batch: str
    extractor: str
    note: str
    n_evidence: int
    evidence_more: int
    evidence: list[Evidence] = field(default_factory=list)
    relations: list[dict] = field(default_factory=list)     # {"rel", "to"|"from": fact id}
    conflicts: list[int] = field(default_factory=list)      # active facts with another value for the same thing

    @property
    def ref(self) -> str:
        return f"fact:{self.id}"


@dataclass
class Entity:
    id: int
    kind: str
    name: str
    status: str
    aliases: list[dict]
    n_facts: int
    created: str
    updated: str

    @property
    def ref(self) -> str:
        return f"entity:{self.id}"


@dataclass
class Note:
    id: int
    prompt_hash: str
    source_hash: str
    chat: str
    ask: str
    kind: str
    title: str
    text: str
    status: str
    created: str
    updated: str
    sources: list[tuple[str, str]]
    reused: bool = field(default=False, compare=False)

    @property
    def ref(self) -> str:
        return f"note:{self.id}"


@dataclass
class FactWrite:
    id: int
    new: bool
    status: str
    evidence_added: int
    evidence_cut: int
    conflicts: list[int]


@dataclass
class BatchResult:
    batch: str | None
    reused: bool
    facts: list[FactWrite]
    entities: list[int]
    notes: list[dict]               # {"id", "reused"}
    relations: int                  # relations added

    @property
    def new_facts(self) -> int:
        return sum(1 for f in self.facts if f.new)

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict, *, reused: bool) -> "BatchResult":
        return cls(batch=d.get("batch"), reused=reused, facts=[FactWrite(**f) for f in d.get("facts", [])],
                   entities=list(d.get("entities", [])), notes=list(d.get("notes", [])),
                   relations=int(d.get("relations", 0)))


@dataclass
class Hit:
    layer: str
    id: str                         # "fact:12", "turn:4", "result:by_month" ... (fetch() takes it)
    score: float
    text: str                       # one line for the AI
    refs: list[str]                 # source refs and result rows behind it
    chat: str = ""                  # "" for session-wide layers


@dataclass
class Brief:
    text: str
    tokens: int
    ids: list[str]
    static: str
    dynamic: str
    left_out: int                   # matches that did not fit the budget


# ------------------------------------------------------------------------------------------------ validation
def _time(v: Any, what: str) -> str | None:
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not _TIME.match(v.strip()) or _time_parts(v.strip()) is None:
        raise MemoryStoreError(f"{what} must be a real ISO 8601 date or time (YYYY, YYYY-MM, YYYY-MM-DD or "
                               "YYYY-MM-DDThh:mm[:ss][Z])")
    return v.strip()


_TIME_PARTS = re.compile(r"(\d{4})(?:-(\d{2})(?:-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?"
                         r"(Z|[+-]\d{2}:?\d{2})?)?)?)?\Z")


def _time_parts(s: str) -> tuple | None:
    """(year, month, day, hour, minute, second, fraction, offset minutes) with None for parts not given; None when
    a part is out of range (month 13, 31 April, 24:00, an offset past 14 h)."""
    m = _TIME_PARTS.match(s)
    if not m:
        return None
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    y = int(y)
    if y < 1:
        return None
    mo = int(mo) if mo else None
    if mo is not None and not 1 <= mo <= 12:
        return None
    d = int(d) if d else None
    if d is not None and not 1 <= d <= calendar.monthrange(y, mo)[1]:
        return None
    h = int(h) if h else None
    mi = int(mi) if mi else None
    if h is not None and not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    sec = int(sec) if sec else None
    if sec is not None and not 0 <= sec <= 59:
        return None
    off = None
    if tz:
        if tz == "Z":
            off = 0
        else:
            digits = tz[1:].replace(":", "")
            oh, om = int(digits[:2]), int(digits[2:])
            if oh > 14 or om > 59:
                return None
            off = (oh * 60 + om) * (1 if tz[0] == "+" else -1)
    return (y, mo, d, h, mi, sec, frac, off)


def time_bound(s: str | None, *, upper: bool) -> str | None:
    """A comparable UTC-like "YYYY-MM-DDThh:mm:ss.fffffffff" for an ISO time as stored: a partial one stands for
    its whole range ("2024-05" from 2024-05-01T00:00:00 to 2024-05-31T23:59:59.999999999), so validity written at
    different precisions compares by what it means, not as text. A time with an offset is moved to UTC (one
    without is compared as written). None for None."""
    if not s:
        return None
    p = _time_parts(s)
    if p is None:
        return s
    y, mo, d, h, mi, sec, frac, off = p
    if mo is None:
        mo = 12 if upper else 1
    if d is None:
        d = calendar.monthrange(y, mo)[1] if upper else 1
    if h is None:
        h, mi = (23, 59) if upper else (0, 0)
    if sec is None:
        sec = 59 if upper else 0
    if frac is None:
        frac = "999999999" if upper else "0"
    if off:
        try:
            t = _dt.datetime(y, mo, d, h, mi, sec) - _dt.timedelta(minutes=off)
            y, mo, d, h, mi, sec = t.year, t.month, t.day, t.hour, t.minute, t.second
        except OverflowError:
            pass                            # year 1 or 9999 at the edge: compared as written
    return f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{sec:02d}.{frac.ljust(9, '0')}"


def _free(v: Any, what: str, cap: int, *, empty: bool = False) -> str:
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise MemoryStoreError(f"{what} must be text.")
    if not v.strip() and not empty:
        raise MemoryStoreError(f"{what} is missing.")
    if len(v) > cap:
        raise MemoryStoreError(f"{what} is longer than {cap:,} characters; it was not saved (nothing is cut).")
    return utf8_text(v, what)


def _value(v: Any) -> Any:
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        raise MemoryStoreError("A fact's value is text or a number (write true/false and dates as text).")
    if isinstance(v, int) and not -2 ** 63 <= v < 2 ** 63:
        raise MemoryStoreError("A whole-number value must fit in 64 bits; write it as text.")
    if isinstance(v, float) and not math.isfinite(v):
        raise MemoryStoreError("A fact's value cannot be NaN or infinite.")
    if isinstance(v, str):
        _free(v, "A fact's value", MAX_VALUE_CHARS)
    return v


def value_key(v: Any) -> str:
    """The exact-match key of a value: numbers by value (10 == 10.0, never == "10"), text by text_key."""
    if isinstance(v, int):
        return f"n:{v}"
    if isinstance(v, float):
        return f"n:{int(v)}" if v.is_integer() and abs(v) < 2 ** 53 else f"n:{v!r}"
    return "t:" + text_key(v)


def _chat_id(v: Any, what: str = "The chat id") -> str:
    if v in (None, ""):
        return ""
    if not workspace.valid_chat_id(v):
        raise MemoryStoreError(f"{what} is not a chat id.")
    return v


def _items(v: Any) -> list:
    """A list from a list argument, or one item given alone ("e:1" is one ref, never its characters)."""
    if v is None:
        return []
    if isinstance(v, (str, bytes, dict, int)) and not isinstance(v, bool):
        return [v]
    return list(v)


def _fact_handle(v: Any) -> str:
    """A fact named in a batch: "fact:<id>" (or an int) for a stored fact, "new:<n>" for one of the same batch."""
    if isinstance(v, int) and not isinstance(v, bool) and v > 0:
        return f"fact:{v}"
    if isinstance(v, str) and re.fullmatch(r"(?:fact|new):\d{1,18}", v):
        return v
    raise MemoryStoreError("A fact is named by its id (fact:<n>) or by the handle Batch.fact returned (new:<n>).")


def _evidence_item(e: Any, chat: str) -> dict:
    if isinstance(e, str):
        e = {"ref": e}
    if not isinstance(e, dict):
        raise MemoryStoreError("Evidence is a source ref (e:/f:/s:) or {ref | result+row | fact, quote, ...}.")
    unknown = set(e) - {"ref", "chat", "result", "hash", "row", "column", "fact", "quote", "observed_at"}
    if unknown:
        raise MemoryStoreError(f"Evidence has unknown keys: {', '.join(sorted(unknown))[:200]}.")
    ref = e.get("ref") or ""
    if ref and (not isinstance(ref, str) or not workspace.REF_RE.fullmatch(ref)):
        raise MemoryStoreError("An evidence ref is e:<email id>, f:<file id> or s:<file id>:<tab>:<table>:<row>.")
    result = e.get("result") or ""
    out = {"ref": ref, "chat": "", "result": "", "hash": "", "row": None, "column": "", "fact": None,
           "quote": None, "observed_at": _time(e.get("observed_at"), "An evidence date")}
    if result:
        if not isinstance(result, str) or not _RESULT_NAME.fullmatch(result):
            raise MemoryStoreError("An evidence result is a result-set name of the chat.")
        out["result"] = result
        out["chat"] = _chat_id(e.get("chat") or chat, "The evidence's chat")
        if not out["chat"]:
            raise MemoryStoreError("Evidence from a result set needs its chat.")
        out["hash"] = _free(e.get("hash") or "", "The result hash", 200, empty=True)
        row = e.get("row")
        if row is not None and (isinstance(row, bool) or not isinstance(row, int) or row < 1):
            raise MemoryStoreError("An evidence row is the result's row number (from 1).")
        out["row"] = row
        out["column"] = _free(e.get("column") or "", "The evidence column", 200, empty=True)
    if e.get("fact") is not None:
        out["fact"] = _fact_handle(e["fact"])
    if not (ref or result or out["fact"]):
        raise MemoryStoreError("Evidence needs a source ref, a result row or a fact.")
    quote = e.get("quote")
    if quote is not None:
        if isinstance(quote, (int, float)) and not isinstance(quote, bool):
            quote = repr(quote) if isinstance(quote, float) else str(quote)
        out["quote"] = _free(quote, "An evidence quote", MAX_QUOTE_CHARS, empty=True)
    return out


def _note_sources(sources: Any, chat: str) -> list[tuple[str, str]]:
    if isinstance(sources, dict):
        sources = list(sources.items())
    if not sources:
        raise MemoryStoreError("A note needs the sources it covers (a note is never the only copy of anything).")
    if len(sources) > MAX_NOTE_SOURCES:
        raise MemoryStoreError(f"A note covers at most {MAX_NOTE_SOURCES:,} sources; split it.")
    out: dict[str, str] = {}
    for item in sources:
        if not (isinstance(item, (list, tuple)) and len(item) == 2):
            raise MemoryStoreError("A note's sources are (ref, content hash) pairs.")
        ref, h = item
        if not isinstance(ref, str) or not (workspace.REF_RE.fullmatch(ref) or _NOTE_REF.fullmatch(ref)):
            raise MemoryStoreError("A note source is a source ref (e:/f:/s:) or a memory id (result:, turn:, "
                                   "fact: ...).")
        if ref.startswith(_CHAT_REF) and not chat:
            raise MemoryStoreError("A note over a chat's results or turns belongs to that chat: give its chat.")
        if not isinstance(h, str) or not h or len(h) > 200:
            raise MemoryStoreError("A note source needs its content hash (text).")
        out[ref] = h
    return sorted(out.items())


# ------------------------------------------------------------------------------------------------ batches
class Batch:
    """Entities, facts, relations and notes to write together (submit) or queue (IngestQueue.put). Everything is
    checked as it is added, so a bad item fails here, before anything is written. batch_id makes the write
    idempotent across retries: give the same id to the same piece of work (e.g. "collect:<run>:<batch no>")."""

    def __init__(self, batch_id: str | None = None, *, chat: str = "", ask: str = "", extractor: str = ""):
        if batch_id is not None:
            batch_id = _free(batch_id, "The batch id", 200)
        self.id = batch_id
        self.chat = _chat_id(chat)
        self.ask = _free(ask, "The ask id", 200, empty=True)
        self.extractor = _free(extractor, "The extractor", 200, empty=True)
        self.ops: list[dict] = []
        self._n_facts = 0
        self._bytes = 0

    def __len__(self) -> int:
        return len(self.ops)

    def _add(self, op: dict) -> None:
        if len(self.ops) >= MAX_BATCH_OPS:
            raise MemoryFull(f"A batch holds at most {MAX_BATCH_OPS:,} items; submit this one and start another.")
        size = len(json.dumps(op, ensure_ascii=False))
        if self._bytes + size > MAX_BATCH_BYTES:
            raise MemoryFull(f"A batch holds at most {MAX_BATCH_BYTES // 1024 ** 2} MB; submit this one and start "
                             "another.")
        self._bytes += size
        self.ops.append(op)

    @staticmethod
    def _subject(subject: Any) -> dict:
        if isinstance(subject, str) and re.fullmatch(r"entity:\d{1,18}", subject):
            return {"id": int(subject.split(":")[1])}
        if isinstance(subject, dict) and set(subject) <= {"kind", "name"}:
            subject = (subject.get("kind"), subject.get("name"))
        if isinstance(subject, (tuple, list)) and len(subject) == 2:
            return {"kind": _free(subject[0], "An entity kind", MAX_KIND),
                    "name": _free(subject[1], "An entity name", MAX_NAME)}
        raise MemoryStoreError("A subject is (kind, name) or an entity id (entity:<n>).")

    def entity(self, kind: str, name: str, aliases: Iterable[str] = (), *, alias_type: str = "alias") -> dict:
        """Name an entity and add aliases (other names, identifiers). Returns the subject to use in fact()."""
        subject = self._subject((kind, name))
        names = [_free(a, "An alias", MAX_NAME) for a in _items(aliases)]
        if len(names) > MAX_ALIASES:
            raise MemoryStoreError(f"An entity has at most {MAX_ALIASES:,} aliases.")
        self._add({"op": "entity", **subject, "aliases": names,
                   "alias_type": _free(alias_type, "The alias type", MAX_KIND)})
        return subject

    def fact(self, subject: Any, attribute: str, value: Any, *, evidence: Iterable[Any] = (), vtype: str | None = None,
             unit: str = "", confidence: float | None = None, observed_at: str | None = None,
             valid_from: str | None = None, valid_to: str | None = None, derived: bool = False,
             derived_from: Iterable[Any] = (), supersedes: Iterable[Any] = (), extends: Iterable[Any] = (),
             note: str = "") -> str:
        """One fact. Asserted facts need evidence; derived ones need evidence or derived_from (the facts they come
        from, which must be asserted). supersedes: the facts this one updates. Returns a handle ("new:<n>") that
        relate() and later facts of this batch can name."""
        ev = _items(evidence)
        if len(ev) > MAX_EVIDENCE_ITEMS:
            raise MemoryStoreError(f"At most {MAX_EVIDENCE_ITEMS:,} evidence items per fact in one write.")
        items = [_evidence_item(e, self.chat) for e in ev]
        dfrom = [_fact_handle(x) for x in _items(derived_from)]
        if dfrom and not derived:
            raise MemoryStoreError("derived_from is for derived facts (derived=True).")
        if not items and not dfrom:
            raise MemoryStoreError("A fact needs its evidence (or, when derived, the facts it was derived from).")
        if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                                       or not 0 <= confidence <= 1):
            raise MemoryStoreError("confidence is a number from 0 to 1.")
        v = _value(value)
        vf, vt = _time(valid_from, "valid_from"), _time(valid_to, "valid_to")
        if vf and vt and time_bound(vt, upper=True) < time_bound(vf, upper=False):
            raise MemoryStoreError("valid_to is before valid_from.")
        handle = f"new:{self._n_facts}"
        self._add({"op": "fact", "h": handle, "subject": self._subject(subject),
                   "attribute": _free(attribute, "An attribute", MAX_ATTRIBUTE), "value": v,
                   "vtype": _free(vtype or ("number" if isinstance(v, (int, float)) else "text"), "vtype", MAX_KIND),
                   "unit": _free(unit, "A unit", MAX_UNIT, empty=True),
                   "confidence": None if confidence is None else float(confidence),
                   "origin": "derived" if derived else "asserted", "observed_at": _time(observed_at, "observed_at"),
                   "valid_from": vf, "valid_to": vt, "evidence": items, "derived_from": dfrom,
                   "supersedes": [_fact_handle(x) for x in _items(supersedes)],
                   "extends": [_fact_handle(x) for x in _items(extends)],
                   "note": _free(note, "A fact note", 2_000, empty=True)})
        self._n_facts += 1
        return handle

    def relate(self, src: Any, rel: str, dst: Any) -> None:
        """src <rel> dst: "updates" (src supersedes dst), "extends", "derives" (src was derived from dst)."""
        if rel not in RELATIONS:
            raise MemoryStoreError(f"A relation is one of {', '.join(RELATIONS)}.")
        self._add({"op": "relate", "src": _fact_handle(src), "rel": rel, "dst": _fact_handle(dst)})

    def note(self, prompt_hash: str, sources: Any, text: str, *, kind: str = "", title: str = "",
             chat: str | None = None) -> int:
        """A note over these (ref, content hash) sources made with this instruction (prompt_hash). Returns its
        position in the batch result's notes."""
        chat = _chat_id(self.chat if chat is None else chat)
        self._add({"op": "note", "prompt_hash": _free(prompt_hash, "The prompt hash", 200),
                   "sources": _note_sources(sources, chat), "text": _free(text, "A note", MAX_NOTE_CHARS),
                   "kind": _free(kind, "A note kind", MAX_NOTE_LABEL, empty=True),
                   "title": _free(title, "A note title", MAX_NOTE_LABEL, empty=True), "chat": chat})
        return sum(1 for o in self.ops if o["op"] == "note") - 1

    def payload(self) -> str:
        return json.dumps({"v": 1, "id": self.id, "chat": self.chat, "ask": self.ask, "extractor": self.extractor,
                           "ops": self.ops}, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    def digest(self) -> str:
        return content_hash(self.payload())

    @classmethod
    def from_payload(cls, text: str) -> "Batch":
        d = json.loads(text)
        b = cls(d.get("id"), chat=d.get("chat") or "", ask=d.get("ask") or "", extractor=d.get("extractor") or "")
        b.ops = list(d.get("ops") or [])
        b._n_facts = sum(1 for o in b.ops if o.get("op") == "fact")
        return b


# ------------------------------------------------------------------------------------------------ the session store
_FACT_COLS = ("f.id, f.subject, e.kind, e.name, f.attribute, f.value, f.vtype, f.unit, f.confidence, f.origin, "
              "f.status, f.observed_at, f.valid_from, f.valid_to, f.learned_at, f.updated_at, f.superseded_by, "
              "f.chat, f.ask, f.batch, f.extractor, f.note, f.n_evidence, f.evidence_more")
_EV_COLS = "ref, chat, result, result_hash, row, col, of_fact, quote, observed_at, batch, added_at"
_NOTE_COLS = "id, prompt_hash, source_hash, chat, ask, kind, title, text, status, created, updated"


def _overlap(a_from, a_to, b_from, b_to) -> bool:
    """Do two stated validity ranges overlap (open ends overlap everything)? Partial dates stand for their whole
    range (time_bound), so "to 2024-05" overlaps "from 2024-05-20"."""
    a_from, b_from = time_bound(a_from, upper=False), time_bound(b_from, upper=False)
    a_to, b_to = time_bound(a_to, upper=True), time_bound(b_to, upper=True)
    return (a_from is None or b_to is None or a_from <= b_to) and (b_from is None or a_to is None or b_from <= a_to)


def _migrate(conn: sqlite3.Connection, stored: dict) -> None:
    """Bring a memory file of an older version up to MEMORY_VERSION (inside ensure_schema's transaction; tables
    that do not exist yet are made by the schema script)."""
    ecols = {r[1] for r in conn.execute("PRAGMA table_info(entities)")}
    if ecols and "chat" not in ecols:
        # entities of an older file count as shared knowledge: never deleted with a chat
        conn.execute("ALTER TABLE entities ADD COLUMN chat TEXT NOT NULL DEFAULT ''")
    fcols = {r[1] for r in conn.execute("PRAGMA table_info(facts)")}
    if fcols and "unit_key" not in fcols:
        conn.execute("ALTER TABLE facts ADD COLUMN unit_key TEXT NOT NULL DEFAULT ''")
        for fid, unit in conn.execute("SELECT id, unit FROM facts WHERE unit != ''").fetchall():
            conn.execute("UPDATE facts SET unit_key=? WHERE id=?", (text_key(unit), fid))


# a (subject, attribute) group whose facts may disagree: other values, or the same value in other units
_DIFFERENT = "(COUNT(DISTINCT value_key) > 1 OR COUNT(DISTINCT NULLIF(unit_key, '')) > 1)"


def memory_dir(session_dir: Path) -> Path:
    return Path(session_dir) / MEMORY_DIR


def memory_path(session_dir: Path) -> Path:
    return memory_dir(session_dir) / MEMORY_FILE


class SessionMemory:
    """The session-wide memory file (L3 entities and facts, L4 notes, the ingestion inbox, their FTS index)."""

    def __init__(self, session_dir: Path, *, create: bool = True):
        self.session_dir = Path(session_dir)
        self.path = memory_path(self.session_dir)
        if not create and not self.path.exists():
            raise FileNotFoundError("This session has no memory yet.")
        if create:
            memory_dir(self.session_dir).mkdir(mode=0o700, exist_ok=True)
        self.conn = _connect(self.path, create=create)
        self._lock = threading.RLock()
        try:
            # a file already set up is only read here: opening to read never takes the write lock, and a reader's
            # open (create=False) of a file not set up while another writer holds it is a read-only view instead of
            # a wait (chatmemory.open_schema)
            self._shadowed = open_schema(self.conn, SCHEMA, {"version": MEMORY_VERSION}, own=SCHEMA,
                                         migrate=_migrate, wait=create)
        except Exception:
            self.conn.close()
            raise
        if self._shadowed:
            log.info("memory: opened read-only (being written; set up at the first write)")
        self.finish_pending()

    @property
    def read_only(self) -> bool:
        """True while this connection sees the file through empty shadows (see chatmemory.open_schema)."""
        return bool(self._shadowed)

    def _writable(self, busy_ms: int | None = None) -> None:
        """Before a write on a read-only view: set the file up (waiting at most busy_ms) and drop the shadows."""
        if not self._shadowed:
            return
        with self._lock:
            if not self._shadowed:
                return
            drop_shadows(self.conn, self._shadowed)
            try:
                ensure_schema(self.conn, SCHEMA, {"version": MEMORY_VERSION}, migrate=_migrate, busy_ms=busy_ms)
            except BaseException:
                self._shadowed = open_schema(self.conn, SCHEMA, {"version": MEMORY_VERSION}, own=SCHEMA,
                                             migrate=_migrate, wait=False)
                raise
            self._shadowed = []

    @classmethod
    def open(cls, session_dir: Path, *, create: bool = True) -> "SessionMemory | None":
        try:
            return cls(session_dir, create=create)
        except FileNotFoundError:
            return None

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "SessionMemory":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def size(self) -> int:
        total = 0
        for suffix in ("", "-wal"):
            try:
                total += Path(str(self.path) + suffix).stat().st_size
            except OSError:
                pass
        return total

    def finish_pending(self, busy_ms: int = 0) -> int:
        """Finish the chat clean-ups (drop_chat) that could not run when the chat's last ask was deleted (the file
        was busy): marker files from ask_removed, done here without waiting (still busy: left for the next open).
        Returns how many were finished."""
        folder = pending_dir(self.session_dir)
        if not folder.is_dir():
            return 0
        done = 0
        try:
            markers = sorted(folder.iterdir())
        except OSError:
            return 0
        for p in markers:
            kind, _, chat = p.name.partition("~")
            if kind != "chat" or not workspace.valid_chat_id(chat):
                continue
            if not chat_in_use(self.session_dir, chat):
                try:
                    self.drop_chat(chat, busy_ms=busy_ms)
                except (MemoryStoreError, sqlite3.Error):
                    continue
            try:
                p.unlink()
            except OSError:
                pass
            done += 1
        if done:
            log.info("memory: %d pending chat clean-ups finished", done)
        return done

    def _write(self, busy_ms: int | None = None):
        if self.size() >= MAX_MEMORY_BYTES:
            raise MemoryFull(f"This upload's memory has reached its size budget ({MAX_MEMORY_BYTES // 1024 ** 3} GB); "
                             "nothing more can be remembered. Older facts and notes are still kept.")
        if disk_room(self.path.parent) <= 0:
            raise MemoryFull("The disk is nearly full, so nothing more can be saved in memory right now.")
        self._writable(busy_ms)
        return _transaction(self.conn, self._lock, busy_ms=busy_ms)

    # -------------------------------------------------------------------------------------------- writes
    def submit(self, batch: Batch) -> BatchResult:
        """Apply a batch in one transaction: durable when this returns, all or nothing. A batch id applied before
        with the same content returns its earlier result (reused) without writing anything; any re-write is
        deduplicated by the exact keys of entities, facts, evidence, relations and notes."""
        payload = batch.payload()
        digest = content_hash(payload)
        with self._write() as c:
            if batch.id is not None:
                r = c.execute("SELECT state, digest, result FROM inbox WHERE batch=?", (batch.id,)).fetchone()
                if r is not None and r[0] == "done" and r[1] == digest and r[2]:
                    return BatchResult.from_dict(json.loads(r[2]), reused=True)
            res = self._apply(c, batch)
            if batch.id is not None:
                self._record(c, batch, digest, res)
        log.info("memory: batch applied (%d facts, %d new, %d notes)", len(res.facts), res.new_facts, len(res.notes))
        return res

    def _record(self, c: sqlite3.Connection, batch: Batch, digest: str, res: BatchResult) -> None:
        now = now_iso()
        c.execute("INSERT INTO inbox(batch, digest, payload, state, n_ops, chat, received_at, applied_at, result) "
                  "VALUES(?,?,'','done',?,?,?,?,?) ON CONFLICT(batch) DO UPDATE SET digest=excluded.digest, "
                  "payload='', state='done', n_ops=excluded.n_ops, chat=excluded.chat, applied_at=excluded.applied_at,"
                  " result=excluded.result, error=''",
                  (batch.id, digest, len(batch.ops), batch.chat, now, now, json.dumps(res.as_dict())))

    def enqueue(self, batch: Batch) -> str:
        """Store a batch in the inbox (durable when this returns) to be applied by drain(). Returns its id (one is
        made when the batch has none). A batch already applied with the same content is not stored again."""
        if batch.id is None:
            batch.id = "q:" + uuid.uuid4().hex
        payload = batch.payload()
        digest = content_hash(payload)
        with self._write() as c:
            r = c.execute("SELECT state, digest FROM inbox WHERE batch=?", (batch.id,)).fetchone()
            if r is not None and r[0] == "done" and r[1] == digest:
                return batch.id
            c.execute("INSERT INTO inbox(batch, digest, payload, state, n_ops, chat, received_at) "
                      "VALUES(?,?,?,'pending',?,?,?) ON CONFLICT(batch) DO UPDATE SET digest=excluded.digest, "
                      "payload=excluded.payload, state='pending', n_ops=excluded.n_ops, chat=excluded.chat, "
                      "error=''", (batch.id, digest, payload, len(batch.ops), batch.chat, now_iso()))
        return batch.id

    def drain(self, limit: int | None = None, *, busy_ms: int | None = None) -> list[BatchResult]:
        """Apply pending inbox batches, oldest first (after a crash, or for a queue). Each is its own transaction;
        one refused is marked failed with the reason and the rest go on. busy_ms: how long each waits for another
        writer (MemoryBusy past it; the batch stays pending)."""
        out: list[BatchResult] = []
        while limit is None or len(out) < limit:
            r = self.conn.execute("SELECT batch FROM inbox WHERE state='pending' ORDER BY received_at, rowid "
                                  "LIMIT 1").fetchone()
            if r is None:
                break
            res = self._apply_pending(r[0], busy_ms=busy_ms)
            if res is not None:
                out.append(res)
        return out

    def _apply_pending(self, bid: str, *, busy_ms: int | None = None) -> BatchResult | None:
        try:
            with self._write(busy_ms) as c:
                r = c.execute("SELECT state, digest, payload FROM inbox WHERE batch=?", (bid,)).fetchone()
                if r is None or r[0] != "pending":
                    return None             # another process took it
                batch = Batch.from_payload(r[2])
                res = self._apply(c, batch)
                self._record(c, batch, r[1], res)
            return res
        except MemoryStoreError as exc:
            if isinstance(exc, (MemoryFull, MemoryBusy)):
                raise
            with self._write(busy_ms) as c:
                c.execute("UPDATE inbox SET state='failed', error=? WHERE batch=?", (str(exc)[:500], bid))
            log.info("memory: queued batch refused (%s)", type(exc).__name__)
            return None

    def batch_state(self, batch_id: str) -> dict | None:
        """{"state": pending|done|failed, "error", "applied_at", "n_ops"} of a batch id; None when never seen."""
        r = self.conn.execute("SELECT state, error, applied_at, n_ops, received_at FROM inbox WHERE batch=?",
                              (batch_id,)).fetchone()
        return None if r is None else {"state": r[0], "error": r[1], "applied_at": r[2], "n_ops": r[3],
                                       "received_at": r[4]}

    def done_batches(self, prefix: str = "") -> set[str]:
        """Ids of the batches already applied (those starting with prefix): what a resumed run can skip."""
        return {r[0] for r in self.conn.execute(
            "SELECT batch FROM inbox WHERE state='done' AND substr(batch, 1, ?)=?", (len(prefix), prefix))}

    # ---- applying one batch (inside the caller's transaction)
    def _apply(self, c: sqlite3.Connection, batch: Batch) -> BatchResult:
        handles: dict[str, int] = {}
        res = BatchResult(batch=batch.id, reused=False, facts=[], entities=[], notes=[], relations=0)
        touched: set[int] = set()
        for op in batch.ops:
            kind = op.get("op")
            if kind == "entity":
                eid = self._entity_id(c, op, aliases=op.get("aliases") or (),
                                      alias_type=op.get("alias_type") or "alias", chat=batch.chat)
                res.entities.append(eid)
            elif kind == "fact":
                fw = self._apply_fact(c, op, batch, handles)
                handles[op["h"]] = fw.id
                res.facts.append(fw)
                touched.add(fw.id)
                for other in op.get("derived_from") or ():
                    res.relations += self._relate(c, fw.id, "derives", self._resolve(c, other, handles), batch.id)
                for other in op.get("supersedes") or ():
                    res.relations += self._relate(c, fw.id, "updates", self._resolve(c, other, handles), batch.id)
                for other in op.get("extends") or ():
                    res.relations += self._relate(c, fw.id, "extends", self._resolve(c, other, handles), batch.id)
            elif kind == "relate":
                src, dst = self._resolve(c, op["src"], handles), self._resolve(c, op["dst"], handles)
                res.relations += self._relate(c, src, op["rel"], dst, batch.id)
                touched.update((src, dst))
            elif kind == "note":
                note = self._put_note(c, op, batch)
                res.notes.append({"id": note.id, "reused": note.reused})
            else:
                raise MemoryStoreError("A batch holds an unknown item.")
        # statuses and conflicts as they stand after the whole batch (a later item may supersede an earlier one)
        for fw in res.facts:
            r = c.execute("SELECT status FROM facts WHERE id=?", (fw.id,)).fetchone()
            fw.status = r[0]
            fw.conflicts = self._conflicts(c, fw.id)
        return res

    def _resolve(self, c: sqlite3.Connection, handle: str, handles: dict[str, int]) -> int:
        if handle.startswith("new:"):
            if handle not in handles:
                raise MemoryStoreError("A relation names a fact of the batch that comes after it.")
            return handles[handle]
        fid = int(handle.split(":")[1])
        if c.execute("SELECT 1 FROM facts WHERE id=?", (fid,)).fetchone() is None:
            raise MemoryStoreError(f"There is no fact:{fid}.")
        return fid

    def _entity_id(self, c: sqlite3.Connection, spec: dict, *, aliases: Iterable[str] = (),
                   alias_type: str = "alias", chat: str = "") -> int:
        """The entity named by spec (made when unknown, with chat as where it was learned). An entity of one chat
        used by a batch of another chat (or of none) becomes shared: it is never deleted with either chat."""
        if "id" in spec:
            if c.execute("SELECT 1 FROM entities WHERE id=?", (spec["id"],)).fetchone() is None:
                raise MemoryStoreError(f"There is no entity:{spec['id']}.")
            eid = int(spec["id"])
        else:
            kind_key, key = text_key(spec["kind"]), text_key(spec["name"])
            r = c.execute("SELECT id FROM entities WHERE kind_key=? AND key=?", (kind_key, key)).fetchone()
            if r is not None:
                eid = r[0]
            else:
                found = [x[0] for x in c.execute(
                    # CROSS JOIN keeps this order: aliases by key first (indexed), never a scan of a whole kind
                    "SELECT DISTINCT a.entity FROM aliases a CROSS JOIN entities e ON e.id=a.entity "
                    "WHERE a.key=? AND e.kind_key=? LIMIT 2", (key, kind_key))]
                if len(found) == 1:
                    eid = found[0]          # one entity is known by this name: it is that one
                else:
                    # unknown, or an alias of several (never guessed): a new entity under its own name
                    now = now_iso()
                    eid = c.execute("INSERT INTO entities(kind, kind_key, name, key, created, updated, chat) "
                                    "VALUES(?,?,?,?,?,?,?)", (spec["kind"], kind_key, spec["name"], key, now,
                                                              now, chat or "")).lastrowid
                    self._entity_fts(c, eid)
        c.execute("UPDATE entities SET chat='' WHERE id=? AND chat!='' AND chat!=?", (eid, chat or ""))
        added = 0
        for a in aliases:
            akey = text_key(a)
            if not akey:
                continue
            n = c.execute("SELECT COUNT(*) FROM aliases WHERE entity=?", (eid,)).fetchone()[0]
            if n >= MAX_ALIASES and c.execute("SELECT 1 FROM aliases WHERE entity=? AND key=?",
                                              (eid, akey)).fetchone() is None:
                raise MemoryFull(f"entity:{eid} has {MAX_ALIASES:,} aliases already; no more can be added.")
            added += c.execute("INSERT OR IGNORE INTO aliases(entity, alias, key, type, added) VALUES(?,?,?,?,?)",
                               (eid, a, akey, alias_type, now_iso())).rowcount
        if added:
            c.execute("UPDATE entities SET updated=? WHERE id=?", (now_iso(), eid))
            self._entity_fts(c, eid)
        return eid

    def _entity_fts(self, c: sqlite3.Connection, eid: int) -> None:
        r = c.execute("SELECT kind, name, status FROM entities WHERE id=?", (eid,)).fetchone()
        rowid = eid * 4 + _SLOT["entity"]
        c.execute("DELETE FROM mem_fts WHERE rowid=?", (rowid,))
        if r is None or r[2] != "active":
            return
        aliases = [a[0] for a in c.execute("SELECT alias FROM aliases WHERE entity=? ORDER BY rowid LIMIT 200",
                                           (eid,))]
        body = " ".join([r[1], r[0], *aliases])[:FTS_CHARS]
        c.execute("INSERT INTO mem_fts(rowid, body, layer, oid, chat) VALUES(?,?,?,?,'')", (rowid, body, "entity",
                                                                                          eid))

    def _fact_fts(self, c: sqlite3.Connection, fid: int) -> None:
        """(Re)index a fact, or drop its rows when it is gone or not active. The session-wide row holds its subject,
        attribute, value, unit, note and its first quotes from the dataset (e:/f:/s: refs, facts); quotes from a
        chat's result sets are private to that chat, so they go in one more row per chat (chat=<that chat>), which
        only that chat's searches see."""
        rowid = fid * 4 + _SLOT["fact"]
        c.execute("DELETE FROM mem_fts WHERE rowid=?", (rowid,))
        for (cid,) in c.execute("SELECT id FROM fact_chat_fts WHERE fact=?", (fid,)).fetchall():
            c.execute("DELETE FROM mem_fts WHERE rowid=?", (cid * 4 + _SLOT["fact_chat"],))
        c.execute("DELETE FROM fact_chat_fts WHERE fact=?", (fid,))
        r = c.execute("SELECT e.name, f.attribute, f.value, f.unit, f.status, f.note FROM facts f "
                      "JOIN entities e ON e.id=f.subject WHERE f.id=?", (fid,)).fetchone()
        if r is None or r[4] not in ACTIVE:
            return
        head = [r[0], r[1], str(r[2]), r[3], r[5]]
        quotes = [q[0] for q in c.execute("SELECT quote FROM evidence WHERE fact=? AND result='' AND quote IS NOT "
                                          "NULL AND quote != '' ORDER BY id LIMIT ?", (fid, FTS_QUOTES))]
        body = " ".join([*head, *(q[:2_000] for q in quotes)])[:FTS_CHARS]
        c.execute("INSERT INTO mem_fts(rowid, body, layer, oid, chat) VALUES(?,?,?,?,'')", (rowid, body, "fact", fid))
        private: dict[str, list[str]] = {}
        for chat, quote in c.execute(
                "SELECT chat, quote FROM (SELECT chat, quote, id, ROW_NUMBER() OVER (PARTITION BY chat ORDER BY id) "
                "AS n FROM evidence WHERE fact=? AND result!='' AND quote IS NOT NULL AND quote != '') WHERE n<=? "
                "ORDER BY chat, id", (fid, FTS_QUOTES)).fetchall():
            private.setdefault(chat, []).append(quote)
        for chat, qs in private.items():
            cid = c.execute("INSERT INTO fact_chat_fts(fact, chat) VALUES(?,?)", (fid, chat)).lastrowid
            body = " ".join([*head, *(q[:2_000] for q in qs)])[:FTS_CHARS]
            c.execute("INSERT INTO mem_fts(rowid, body, layer, oid, chat) VALUES(?,?,?,?,?)",
                      (cid * 4 + _SLOT["fact_chat"], body, "fact", fid, chat))

    def _quote_indexed(self, c: sqlite3.Connection, fid: int, e: dict) -> bool:
        """True when this just-added evidence's quote is among the ones a fact's search rows hold (the first
        FTS_QUOTES of the dataset's, or of its chat's result sets), so the rows are rebuilt."""
        if not e["quote"]:
            return False
        if e["result"]:
            sql, args = "result!='' AND chat=?", (fid, e["chat"])
        else:
            sql, args = "result=''", (fid,)
        n = c.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM evidence WHERE fact=? AND {sql} AND quote IS NOT NULL "
                      "AND quote != '' LIMIT ?)", (*args, FTS_QUOTES + 1)).fetchone()[0]
        return n <= FTS_QUOTES

    def _apply_fact(self, c: sqlite3.Connection, op: dict, batch: Batch, handles: dict[str, int]) -> FactWrite:
        sid = self._entity_id(c, op["subject"], chat=batch.chat)
        value = op["value"]
        attr_key = text_key(op["attribute"])
        fkey = sha("fact", sid, attr_key, value_key(value), text_key(op["unit"]), op["valid_from"] or "",
                   op["valid_to"] or "", op["origin"])
        now = now_iso()
        r = c.execute("SELECT id, n_evidence, observed_at, confidence, evidence_more FROM facts WHERE fkey=?",
                      (fkey,)).fetchone()
        new = r is None
        if new:
            fid = c.execute(
                "INSERT INTO facts(fkey, subject, attribute, attr_key, value, value_key, vtype, unit, unit_key, "
                "confidence, origin, status, observed_at, valid_from, valid_to, learned_at, updated_at, chat, ask, "
                "batch, extractor, note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fkey, sid, op["attribute"], attr_key, value, value_key(value), op["vtype"], op["unit"],
                 text_key(op["unit"]), op["confidence"], op["origin"], op["origin"], op["observed_at"],
                 op["valid_from"], op["valid_to"], now, now, batch.chat, batch.ask, batch.id or "", batch.extractor,
                 op["note"])).lastrowid
            n_ev, observed, conf, more = 0, op["observed_at"], op["confidence"], 0
        else:
            fid, n_ev, observed, conf, more = r
            if op["observed_at"] and (observed is None or op["observed_at"] < observed):
                observed = op["observed_at"]
            if op["confidence"] is not None and (conf is None or op["confidence"] > conf):
                conf = op["confidence"]
        added = cut = promoted = 0
        reindex = new
        for e in op["evidence"]:
            of_fact = None
            if e["fact"] is not None:
                of_fact = self._resolve(c, e["fact"], handles)
                t = c.execute("SELECT origin, status FROM facts WHERE id=?", (of_fact,)).fetchone()
                if t[0] == "derived":
                    raise MemoryStoreError(f"fact:{of_fact} is derived; a derived fact is never evidence for another "
                                           "fact (give the sources it was derived from).")
                if t[1] == "forgotten":
                    raise MemoryStoreError(f"fact:{of_fact} was forgotten; it cannot be evidence.")
                if of_fact == fid:
                    raise MemoryStoreError("A fact cannot be its own evidence.")
            ekey = sha("ev", e["ref"], e["chat"], e["result"], e["row"], e["column"], of_fact, e["quote"])
            if n_ev >= MAX_EVIDENCE_PER_FACT:
                # past the cap: kept as its source only (no quote), once per ekey, so writing it again does not count
                # it again
                if c.execute("SELECT 1 FROM evidence WHERE fact=? AND ekey=?", (fid, ekey)).fetchone() is None:
                    cut += c.execute(
                        "INSERT OR IGNORE INTO evidence_over(fact, ekey, ref, chat, result, row, col, of_fact, batch, "
                        "added_at) VALUES(?,?,?,?,?,?,?,?,?,?)", (fid, ekey, e["ref"], e["chat"], e["result"],
                                                                 e["row"], e["column"], of_fact, batch.id or "",
                                                                 now)).rowcount
                continue
            got = c.execute(
                "INSERT OR IGNORE INTO evidence(fact, ekey, ref, chat, result, result_hash, row, col, of_fact, quote, "
                "observed_at, batch, added_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fid, ekey, e["ref"], e["chat"], e["result"], e["hash"], e["row"], e["column"], of_fact, e["quote"],
                 e["observed_at"], batch.id or "", now)).rowcount
            if got:
                added += 1
                n_ev += 1
                if more + cut - promoted > 0:         # it may have been kept past the cap before (room was made)
                    promoted += c.execute("DELETE FROM evidence_over WHERE fact=? AND ekey=?", (fid, ekey)).rowcount
                if not reindex and self._quote_indexed(c, fid, e):
                    reindex = True
                if e["observed_at"] and (observed is None or e["observed_at"] < observed):
                    observed = e["observed_at"]
        changed = bool(added or cut) and not new
        c.execute("UPDATE facts SET n_evidence=?, evidence_more=evidence_more+?, observed_at=?, confidence=?"
                  + (", updated_at=?" if changed else "") + " WHERE id=?",
                  (n_ev, cut - promoted, observed, conf, *((now,) if changed else ()), fid))
        if reindex:
            self._fact_fts(c, fid)
        status = c.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[0]
        return FactWrite(id=fid, new=new, status=status, evidence_added=added, evidence_cut=cut, conflicts=[])

    def _relate(self, c: sqlite3.Connection, src: int, rel: str, dst: int, batch_id: str | None) -> int:
        if src == dst:
            return 0
        s = c.execute("SELECT origin, status, subject FROM facts WHERE id=?", (src,)).fetchone()
        d = c.execute("SELECT origin, status, subject FROM facts WHERE id=?", (dst,)).fetchone()
        if s is None or d is None:
            raise MemoryStoreError("A relation names a fact that does not exist.")
        if rel == "derives":
            if s[0] != "derived":
                raise MemoryStoreError(f"fact:{src} is asserted; only a derived fact is derived from others.")
            if d[0] == "derived":
                raise MemoryStoreError(f"fact:{dst} is derived; a derived fact is never evidence for another fact.")
            if d[1] == "forgotten":
                raise MemoryStoreError(f"fact:{dst} was forgotten; nothing can be derived from it.")
        if rel == "updates":
            if s[2] != d[2]:
                raise MemoryStoreError("A fact only updates a fact about the same entity.")
            if s[0] == "derived" and d[0] == "asserted":
                # an inference never retires a sourced fact: write the new value as an asserted fact with its
                # evidence, or keep both (they show as a conflict)
                raise MemoryStoreError(f"fact:{src} is derived and fact:{dst} rests on evidence; a derived fact "
                                       "never updates an asserted one (both stay, side by side).")
            # no cycles: dst must not already (transitively) update src
            seen, stack = set(), [dst]
            while stack:
                x = stack.pop()
                if x == src:
                    raise MemoryStoreError(f"fact:{dst} already supersedes fact:{src} (directly or through others).")
                if x in seen or len(seen) > 100_000:
                    continue
                seen.add(x)
                stack.extend(r[0] for r in c.execute("SELECT dst FROM relations WHERE src=? AND rel='updates'", (x,)))
        got = c.execute("INSERT OR IGNORE INTO relations(src, rel, dst, created, batch) VALUES(?,?,?,?,?)",
                        (src, rel, dst, now_iso(), batch_id or "")).rowcount
        if rel == "updates" and d[1] in ACTIVE:
            c.execute("UPDATE facts SET status='superseded', superseded_by=?, updated_at=? WHERE id=?",
                      (src, now_iso(), dst))
            self._fact_fts(c, dst)
        return got

    def _conflicts(self, c: sqlite3.Connection, fid: int) -> list[int]:
        """Active facts that disagree with this one: same subject and attribute, overlapping validity, and another
        value, or the same value in another unit (10 USD vs 10 EUR; a value written without a unit agrees with
        any unit)."""
        f = c.execute("SELECT subject, attr_key, value_key, unit_key, valid_from, valid_to, status FROM facts "
                      "WHERE id=?", (fid,)).fetchone()
        if f is None or f[6] not in ACTIVE:
            return []
        return [r[0] for r in c.execute(
            "SELECT id, valid_from, valid_to FROM facts WHERE subject=? AND attr_key=? AND id!=? AND "
            "(value_key!=? OR (unit_key!=? AND unit_key!='' AND ?!='')) AND status IN ('asserted','derived') "
            "ORDER BY id LIMIT 1000", (f[0], f[1], fid, f[2], f[3], f[3]))
            if _overlap(f[4], f[5], r[1], r[2])]

    def _put_note(self, c: sqlite3.Connection, op: dict, batch: Batch | None) -> Note:
        sources = [tuple(s) for s in op["sources"]]
        chat = op.get("chat") or ""
        source_hash = sha("src", sources)
        refs_key = sha("refs", [r for r, _ in sources])
        nkey = sha("note", op["prompt_hash"], source_hash, chat)
        now = now_iso()
        r = c.execute("SELECT id, status FROM notes WHERE nkey=?", (nkey,)).fetchone()
        if r is not None:
            nid = r[0]
            if r[1] == "stale":
                # its sources are back to the content it was written from: it is right again
                c.execute("UPDATE notes SET status='active', updated=? WHERE id=?", (now, nid))
                self._note_fts(c, nid)
            note = self._note(c, nid)
            note.reused = True
        else:
            nid = c.execute(
                "INSERT INTO notes(nkey, prompt_hash, source_hash, refs_key, chat, ask, kind, title, text, created, "
                "updated, batch) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (nkey, op["prompt_hash"], source_hash, refs_key, chat, batch.ask if batch else op.get("ask", ""),
                 op["kind"], op["title"], op["text"], now, now, (batch.id or "") if batch else "")).lastrowid
            c.executemany("INSERT INTO note_sources(note, ref, content_hash) VALUES(?,?,?)",
                          [(nid, ref, h) for ref, h in sources])
            self._note_fts(c, nid)
            note = self._note(c, nid)
        # the same instruction over the same sources with other content: those older notes are stale now
        for (old,) in c.execute("SELECT id FROM notes WHERE prompt_hash=? AND refs_key=? AND chat=? AND id!=? AND "
                                "status='active'", (op["prompt_hash"], refs_key, chat, nid)).fetchall():
            c.execute("UPDATE notes SET status='stale', updated=? WHERE id=?", (now, old))
            self._note_fts(c, old)
        return note

    def _note_fts(self, c: sqlite3.Connection, nid: int) -> None:
        rowid = nid * 4 + _SLOT["note"]
        c.execute("DELETE FROM mem_fts WHERE rowid=?", (rowid,))
        r = c.execute("SELECT title, text, status, chat, kind FROM notes WHERE id=?", (nid,)).fetchone()
        if r is None or r[2] != "active":
            return
        c.execute("INSERT INTO mem_fts(rowid, body, layer, oid, chat) VALUES(?,?,?,?,?)",
                  (rowid, f"{r[0]} {r[4]} {r[1]}"[:FTS_CHARS], "note", nid, r[3]))

    # ---- one-call writes
    def add_fact(self, subject: Any, attribute: str, value: Any, *, chat: str = "", ask: str = "",
                 extractor: str = "", **kw) -> FactWrite:
        """One fact in its own transaction (Batch.fact's arguments)."""
        b = Batch(chat=chat, ask=ask, extractor=extractor)
        b.fact(subject, attribute, value, **kw)
        return self.submit(b).facts[0]

    def put_note(self, prompt_hash: str, sources: Any, text: str, *, kind: str = "", title: str = "",
                 chat: str = "", ask: str = "") -> Note:
        """Keep a note (or get the one already kept for this instruction over these unchanged sources)."""
        b = Batch(chat=chat, ask=ask)
        b.note(prompt_hash, sources, text, kind=kind, title=title)
        with self._write() as c:
            return self._put_note(c, b.ops[0], b)

    def find_note(self, prompt_hash: str, sources: Any, *, chat: str = "") -> Note | None:
        """The active note made with this instruction over these sources with these content hashes: reuse it
        instead of reading them again. None when there is none (or a source changed since)."""
        chat = _chat_id(chat)
        try:
            srcs = _note_sources(sources, chat)
        except MemoryStoreError:
            return None
        nkey = sha("note", prompt_hash, sha("src", [tuple(s) for s in srcs]), chat)
        r = self.conn.execute("SELECT id FROM notes WHERE nkey=? AND status='active'", (nkey,)).fetchone()
        if r is None:
            return None
        note = self._note(self.conn, r[0])
        note.reused = True
        return note

    def invalidate_source(self, ref: str, new_hash: str) -> int:
        """A source's content is now new_hash: the active notes written from other content of it become stale.
        Returns how many."""
        with self._write() as c:
            ids = [r[0] for r in c.execute(
                "SELECT DISTINCT n.id FROM note_sources s JOIN notes n ON n.id=s.note WHERE s.ref=? AND "
                "s.content_hash!=? AND n.status='active'", (ref, new_hash))]
            for nid in ids:
                c.execute("UPDATE notes SET status='stale', updated=? WHERE id=?", (now_iso(), nid))
                self._note_fts(c, nid)
        return len(ids)

    # -------------------------------------------------------------------------------------------- reads
    def _evidence(self, c: sqlite3.Connection, fid: int, limit: int) -> list[Evidence]:
        return [Evidence(ref=r[0], chat=r[1], result=r[2], result_hash=r[3], row=r[4], column=r[5], fact=r[6],
                         quote=r[7], observed_at=r[8], batch=r[9], added_at=r[10])
                for r in c.execute(f"SELECT {_EV_COLS} FROM evidence WHERE fact=? ORDER BY id LIMIT ?",
                                   (fid, limit))]

    def more_evidence(self, fid: int, *, offset: int = 0, limit: int = 1_000) -> list[Evidence]:
        """The evidence of a fact kept past MAX_EVIDENCE_PER_FACT (its sources, without quotes), oldest first."""
        return [Evidence(ref=r[0], chat=r[1], result=r[2], row=r[3], column=r[4], fact=r[5], batch=r[6],
                         added_at=r[7])
                for r in self.conn.execute(
                    "SELECT ref, chat, result, row, col, of_fact, batch, added_at FROM evidence_over WHERE fact=? "
                    "ORDER BY added_at, ekey LIMIT ? OFFSET ?", (int(fid), max(0, int(limit)), max(0, int(offset))))]

    def _fact_obj(self, c: sqlite3.Connection, r: tuple, *, evidence: int = 1_000) -> Fact:
        f = Fact(*r)
        if evidence:
            f.evidence = self._evidence(c, f.id, evidence)
        f.relations = ([{"rel": x[0], "to": x[1]} for x in c.execute(
            "SELECT rel, dst FROM relations WHERE src=? ORDER BY id", (f.id,))]
            + [{"rel": x[0], "from": x[1]} for x in c.execute(
                "SELECT rel, src FROM relations WHERE dst=? ORDER BY id", (f.id,))])
        f.conflicts = self._conflicts(c, f.id)
        return f

    def fact(self, fid: int, *, evidence: int = 1_000) -> Fact | None:
        """A fact exactly as stored, whatever its status, with its evidence (the first N), relations and conflicts."""
        r = self.conn.execute(f"SELECT {_FACT_COLS} FROM facts f JOIN entities e ON e.id=f.subject WHERE f.id=?",
                              (int(fid),)).fetchone()
        return self._fact_obj(self.conn, r, evidence=evidence) if r else None

    def facts(self, subject: Any = None, attribute: str | None = None, *, statuses: Sequence[str] = ACTIVE,
              limit: int = 1_000, evidence: int = 100) -> list[Fact]:
        """Facts (active by default) about one entity (entity:<n> or (kind, name)) and/or one attribute."""
        where, args = [f"f.status IN ({','.join('?' * len(statuses))})"], list(statuses)
        if subject is not None:
            ids = self._subject_ids(subject)
            if not ids:
                return []
            where.append(f"f.subject IN ({','.join('?' * len(ids))})")
            args += ids
        if attribute is not None:
            try:
                utf8_text(str(attribute), "An attribute")
            except MemoryStoreError:
                return []
            where.append("f.attr_key=?")
            args.append(text_key(attribute))
        rows = self.conn.execute(f"SELECT {_FACT_COLS} FROM facts f JOIN entities e ON e.id=f.subject WHERE "
                                 + " AND ".join(where) + " ORDER BY f.id LIMIT ?", (*args, int(limit))).fetchall()
        return [self._fact_obj(self.conn, r, evidence=evidence) for r in rows]

    def _subject_ids(self, subject: Any) -> list[int]:
        if isinstance(subject, int):
            return [subject]
        if isinstance(subject, str) and subject.startswith("entity:"):
            return [int(subject.split(":")[1])]
        return [e.id for e in self.find_entities(*subject)]

    def find_entities(self, kind: str | None, name: str) -> list[Entity]:
        """Entities whose canonical name or an alias is exactly this name (by text_key), of this kind if given."""
        try:
            utf8_text(str(name), "A name")
            utf8_text(str(kind or ""), "A kind")
        except MemoryStoreError:
            return []
        key = text_key(name)
        kind_sql = " AND e.kind_key=?" if kind else ""
        sql = (f"SELECT e.id FROM entities e WHERE e.key=?{kind_sql} UNION SELECT a.entity FROM aliases a "
               f"CROSS JOIN entities e ON e.id=a.entity WHERE a.key=?{kind_sql} ORDER BY 1")
        args = (key, text_key(kind), key, text_key(kind)) if kind else (key, key)
        return [self.entity(r[0]) for r in self.conn.execute(sql, args)]

    def entity(self, eid: int) -> Entity | None:
        r = self.conn.execute("SELECT id, kind, name, status, created, updated FROM entities WHERE id=?",
                              (int(eid),)).fetchone()
        if r is None:
            return None
        aliases = [{"alias": a, "type": t} for a, t in self.conn.execute(
            "SELECT alias, type FROM aliases WHERE entity=? ORDER BY rowid", (r[0],))]
        n = self.conn.execute("SELECT COUNT(*) FROM facts WHERE subject=? AND status IN ('asserted','derived')",
                              (r[0],)).fetchone()[0]
        return Entity(id=r[0], kind=r[1], name=r[2], status=r[3], aliases=aliases, n_facts=n, created=r[4],
                      updated=r[5])

    def contradictions(self, subject: Any = None, attribute: str | None = None, limit: int = 1_000) -> list[list[int]]:
        """Groups of active facts that disagree (same subject and attribute, other values, overlapping validity),
        kept side by side: each group is the fact ids, oldest first."""
        where, args = ["status IN ('asserted','derived')"], []
        if subject is not None:
            ids = self._subject_ids(subject)
            if not ids:
                return []
            where.append(f"subject IN ({','.join('?' * len(ids))})")
            args += ids
        if attribute is not None:
            where.append("attr_key=?")
            args.append(text_key(attribute))
        keys = self.conn.execute("SELECT subject, attr_key FROM facts WHERE " + " AND ".join(where)
                                 + " GROUP BY subject, attr_key HAVING " + _DIFFERENT + " LIMIT ?",
                                 (*args, int(limit))).fetchall()
        groups = []
        for sid, ak in keys:
            ids = [r[0] for r in self.conn.execute(
                "SELECT id FROM facts WHERE subject=? AND attr_key=? AND status IN ('asserted','derived') ORDER BY id",
                (sid, ak))]
            group = sorted({i for i in ids if self._conflicts(self.conn, i)})
            if len(group) > 1:
                groups.append(group)
        return groups

    def history(self, fid: int) -> list[int]:
        """The supersedes chain through this fact, oldest first (each one updated by the next)."""
        back, x, seen = [], int(fid), {int(fid)}
        while True:
            r = self.conn.execute("SELECT dst FROM relations WHERE src=? AND rel='updates' ORDER BY id LIMIT 1",
                                  (x,)).fetchone()
            if r is None or r[0] in seen:
                break
            back.append(r[0])
            seen.add(r[0])
            x = r[0]
        fwd, x = [], int(fid)
        while True:
            r = self.conn.execute("SELECT src FROM relations WHERE dst=? AND rel='updates' ORDER BY id LIMIT 1",
                                  (x,)).fetchone()
            if r is None or r[0] in seen:
                break
            fwd.append(r[0])
            seen.add(r[0])
            x = r[0]
        return list(reversed(back)) + [int(fid)] + fwd

    def _note(self, c: sqlite3.Connection, nid: int) -> Note | None:
        r = c.execute(f"SELECT {_NOTE_COLS} FROM notes WHERE id=?", (int(nid),)).fetchone()
        if r is None:
            return None
        sources = [(x[0], x[1]) for x in c.execute(
            "SELECT ref, content_hash FROM note_sources WHERE note=? ORDER BY ref", (r[0],))]
        return Note(*r, sources=sources)

    def note(self, nid: int) -> Note | None:
        return self._note(self.conn, nid)

    def notes(self, *, chat: str | None = None, ref: str | None = None,
              statuses: Sequence[str] = ("active",)) -> list[Note]:
        """Notes (active by default): session-wide ones and, when chat is given, that chat's; or those covering ref."""
        where, args = [f"n.status IN ({','.join('?' * len(statuses))})"], list(statuses)
        where.append("n.chat IN ('', ?)")
        args.append(chat or "")
        if ref is not None:
            where.append("n.id IN (SELECT note FROM note_sources WHERE ref=?)")
            args.append(ref)
        return [self._note(self.conn, r[0]) for r in self.conn.execute(
            "SELECT n.id FROM notes n WHERE " + " AND ".join(where) + " ORDER BY n.id", args)]

    def counts(self) -> dict:
        c = self.conn
        by = dict(c.execute("SELECT status, COUNT(*) FROM facts GROUP BY status").fetchall())
        conflicts = c.execute("SELECT COUNT(*) FROM (SELECT 1 FROM facts WHERE status IN ('asserted','derived') "
                              "GROUP BY subject, attr_key HAVING " + _DIFFERENT + ")").fetchone()[0]
        return {"facts": sum(by.get(s, 0) for s in ACTIVE), "facts_by_status": by,
                "entities": c.execute("SELECT COUNT(*) FROM entities WHERE status='active'").fetchone()[0],
                "notes": c.execute("SELECT COUNT(*) FROM notes WHERE status='active' AND chat=''").fetchone()[0],
                "conflicting_attributes": conflicts,
                "pending_batches": c.execute("SELECT COUNT(*) FROM inbox WHERE state='pending'").fetchone()[0]}

    # -------------------------------------------------------------------------------------------- forget, chats
    def forget(self, ids: Sequence[tuple[str, int]]) -> dict:
        """Soft delete by exact id ("fact", n) / ("entity", n) / ("note", n): status forgotten, out of recall and
        the brief; evidence and text are kept. Nothing else is touched (forgetting an entity hides it, not its
        facts; forget those by their ids)."""
        out = {"forgotten": [], "already": [], "unknown": []}
        table = {"fact": "facts", "entity": "entities", "note": "notes"}
        self._writable()
        with _transaction(self.conn, self._lock) as c:       # allowed even when the memory is full
            for layer, oid in ids:
                ref = f"{layer}:{oid}"
                r = c.execute(f"SELECT status FROM {table[layer]} WHERE id=?", (int(oid),)).fetchone()
                if r is None:
                    out["unknown"].append(ref)
                    continue
                if r[0] == "forgotten":
                    out["already"].append(ref)
                    continue
                col = "updated_at" if layer == "fact" else "updated"
                c.execute(f"UPDATE {table[layer]} SET status='forgotten', {col}=? WHERE id=?", (now_iso(), int(oid)))
                if layer == "fact":
                    self._fact_fts(c, int(oid))             # drops its session row and its chats' rows
                else:
                    c.execute("DELETE FROM mem_fts WHERE rowid=?", (int(oid) * 4 + _SLOT[layer],))
                out["forgotten"].append(ref)
        log.info("memory: %d forgotten by id", len(out["forgotten"]))
        return out

    def drop_chat(self, chat: str, *, busy_ms: int | None = None) -> dict:
        """A chat was deleted: what is known only from it goes. Evidence from its result sets is removed; facts left
        with no evidence and no inputs (learned only from that chat) are deleted, and so are the facts derived only
        from them; entities first named in that chat and left with no fact go with their aliases; its own notes and
        queued batches go. Facts that also rest on the dataset itself stay, with their evidence counts and search
        rows brought up to date. busy_ms: how long to wait for another writer (MemoryBusy past it)."""
        if not workspace.valid_chat_id(chat):
            return {"evidence": 0, "facts": 0, "notes": 0, "entities": 0}
        n_ev = n_facts = 0
        self._writable(busy_ms)
        with _transaction(self.conn, self._lock, busy_ms=busy_ms) as c:
            touched = {r[0] for r in c.execute("SELECT DISTINCT fact FROM evidence WHERE chat=?", (chat,))}
            touched |= {r[0] for r in c.execute("SELECT DISTINCT fact FROM evidence_over WHERE chat=?", (chat,))}
            touched |= {r[0] for r in c.execute("SELECT id FROM facts WHERE chat=?", (chat,))}
            n_ev = c.execute("DELETE FROM evidence WHERE chat=?", (chat,)).rowcount
            n_ev += c.execute("DELETE FROM evidence_over WHERE chat=?", (chat,)).rowcount
            seen: set[int] = set(touched)
            dropped: set[int] = set()
            while touched:
                gone = [fid for fid in touched if c.execute(
                    "SELECT (SELECT COUNT(*) FROM evidence WHERE fact=?) + (SELECT COUNT(*) FROM evidence_over WHERE "
                    "fact=?) + (SELECT COUNT(*) FROM relations WHERE src=? AND rel='derives')",
                    (fid, fid, fid)).fetchone()[0] == 0]
                nxt: set[int] = set()
                for fid in gone:
                    nxt |= {r[0] for r in c.execute("SELECT src FROM relations WHERE dst=? AND rel='derives'", (fid,))}
                    nxt |= {r[0] for r in c.execute("SELECT fact FROM evidence WHERE of_fact=?", (fid,))}
                    nxt |= {r[0] for r in c.execute("SELECT fact FROM evidence_over WHERE of_fact=?", (fid,))}
                    # what this fact superseded is current again, unless another fact supersedes it too
                    for (back,) in c.execute("SELECT id FROM facts WHERE superseded_by=? AND status='superseded'",
                                             (fid,)).fetchall():
                        other = c.execute("SELECT src FROM relations WHERE dst=? AND rel='updates' AND src!=? "
                                          "ORDER BY id LIMIT 1", (back, fid)).fetchone()
                        if other is not None:
                            c.execute("UPDATE facts SET superseded_by=? WHERE id=?", (other[0], back))
                        else:
                            c.execute("UPDATE facts SET status=origin, superseded_by=NULL, updated_at=? WHERE id=?",
                                      (now_iso(), back))
                            self._fact_fts(c, back)
                    c.execute("DELETE FROM evidence WHERE of_fact=?", (fid,))
                    c.execute("DELETE FROM evidence_over WHERE of_fact=? OR fact=?", (fid, fid))
                    c.execute("DELETE FROM relations WHERE src=? OR dst=?", (fid, fid))
                    c.execute("DELETE FROM facts WHERE id=?", (fid,))
                    self._fact_fts(c, fid)                  # the fact is gone: drops its search rows
                    n_facts += 1
                dropped.update(gone)
                touched = nxt - set(gone)
                seen |= touched
            # the facts that stay lost some evidence: their counts and search rows (indexed quotes) follow
            for fid in sorted(seen - dropped):
                n = c.execute("SELECT COUNT(*) FROM evidence WHERE fact=?", (fid,)).fetchone()[0]
                if n < MAX_EVIDENCE_PER_FACT:
                    # room again under the cap: evidence kept past it moves back (as its source, without a quote)
                    moved = c.execute("SELECT ekey, ref, chat, result, row, col, of_fact, batch, added_at FROM "
                                      "evidence_over WHERE fact=? ORDER BY added_at, ekey LIMIT ?",
                                      (fid, MAX_EVIDENCE_PER_FACT - n)).fetchall()
                    for ekey, ref, ch, res, row, col, of_fact, bid, added in moved:
                        c.execute("INSERT OR IGNORE INTO evidence(fact, ekey, ref, chat, result, row, col, of_fact, "
                                  "batch, added_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                  (fid, ekey, ref, ch, res, row, col, of_fact, bid, added))
                        c.execute("DELETE FROM evidence_over WHERE fact=? AND ekey=?", (fid, ekey))
                    n += len(moved)
                more = c.execute("SELECT COUNT(*) FROM evidence_over WHERE fact=?", (fid,)).fetchone()[0]
                if c.execute("UPDATE facts SET n_evidence=?, evidence_more=? WHERE id=? AND (n_evidence!=? OR "
                             "evidence_more!=?)", (n, more, fid, n, more)).rowcount:
                    self._fact_fts(c, fid)
            # entities first named in this chat, with no fact left about them (whatever its status)
            ents = [r[0] for r in c.execute(
                "SELECT id FROM entities e WHERE chat=? AND NOT EXISTS (SELECT 1 FROM facts f WHERE f.subject=e.id)",
                (chat,))]
            for eid in ents:
                c.execute("DELETE FROM aliases WHERE entity=?", (eid,))
                c.execute("DELETE FROM entities WHERE id=?", (eid,))
                c.execute("DELETE FROM mem_fts WHERE rowid=?", (eid * 4 + _SLOT["entity"],))
            notes = [r[0] for r in c.execute("SELECT id FROM notes WHERE chat=?", (chat,))]
            for nid in notes:
                c.execute("DELETE FROM note_sources WHERE note=?", (nid,))
                c.execute("DELETE FROM mem_fts WHERE rowid=?", (nid * 4 + _SLOT["note"],))
            c.execute("DELETE FROM notes WHERE chat=?", (chat,))
            c.execute("DELETE FROM inbox WHERE chat=?", (chat,))
        log.info("memory: chat %s dropped (%d evidence, %d facts, %d entities, %d notes)", chat[:6], n_ev, n_facts,
                 len(ents), len(notes))
        return {"evidence": n_ev, "facts": n_facts, "notes": len(notes), "entities": len(ents)}

    # -------------------------------------------------------------------------------------------- search
    def search(self, match: str, chat: str = "", limit: int = 60) -> list[tuple[str, int, float, str, str]]:
        """(layer, id, bm25 (lower is better), snippet, body) for an fts_query() expression: session-wide rows and
        the given chat's own notes."""
        try:
            return [(r[0], int(r[1]), float(r[2]), r[3], r[4]) for r in self.conn.execute(
                "SELECT layer, oid, bm25(mem_fts), snippet(mem_fts, 0, '', '', '…', 24), body FROM mem_fts "
                "WHERE mem_fts MATCH ? AND chat IN ('', ?) ORDER BY bm25(mem_fts) LIMIT ?",
                (match, chat or "", max(1, int(limit))))]
        except sqlite3.OperationalError:
            log.info("memory: search failed")
            return []


# ------------------------------------------------------------------------------------------------ the queue
class IngestQueue:
    """For producers that must not wait on the memory: put() stores the batch in the inbox (durable when it returns)
    and one writer thread applies batches in the order they came. close() (or flush()) waits until all are applied.
    A batch the thread could not apply stays in the inbox (pending or failed): drain() at any later open applies
    pending ones; errors() says which were refused."""

    def __init__(self, session_dir: Path):
        self.session_dir = Path(session_dir)
        self._store = SessionMemory(self.session_dir)
        self._q: _queue.Queue = _queue.Queue()
        self._errors: list[tuple[str, str]] = []
        self._thread = threading.Thread(target=self._run, name="memory-ingest", daemon=True)
        self._thread.start()

    def put(self, batch: Batch) -> str:
        bid = self._store.enqueue(batch)
        self._q.put(bid)
        return bid

    def _run(self) -> None:
        own = SessionMemory(self.session_dir)
        try:
            while True:
                bid = self._q.get()
                try:
                    if bid is None:
                        return
                    try:
                        own._apply_pending(bid)
                        st = own.batch_state(bid)
                        if st and st["state"] == "failed":
                            self._errors.append((bid, st["error"]))
                    except Exception as exc:            # kept pending in the inbox: drain() applies it later
                        self._errors.append((bid, type(exc).__name__))
                        log.info("memory: queued batch left pending (%s)", type(exc).__name__)
                finally:
                    self._q.task_done()
        finally:
            own.close()

    def flush(self) -> None:
        self._q.join()

    def errors(self) -> list[tuple[str, str]]:
        return list(self._errors)

    def close(self) -> None:
        self._q.put(None)
        self._thread.join()
        self._store.close()

    def __enter__(self) -> "IngestQueue":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ------------------------------------------------------------------------------------------------ sources
def source_hashes(session_dir: Path, refs: Iterable[str], *, chat: str = "") -> dict[str, str | None]:
    """The current content hash of each source, for notes: an email's own fields, a file's id (files are
    content-addressed), a spreadsheet row's cells, a result set's content hash (in the chat), a turn's text.
    None when the source is not there."""
    out: dict[str, str | None] = {}
    refs = list(dict.fromkeys(refs))
    session_dir = Path(session_dir)
    mail = ix = None
    try:
        for ref in refs:
            out[ref] = None
            if ref.startswith("f:") and workspace.REF_RE.fullmatch(ref):
                out[ref] = ref[2:]
            elif ref.startswith("e:") and workspace.REF_RE.fullmatch(ref):
                if mail is None and (session_dir / "mail.db").exists():
                    mail = sqlite3.connect(indexdb.ro_uri(session_dir / "mail.db"), uri=True, timeout=30)
                if mail is not None:
                    r = mail.execute("SELECT subject, sender_name, sender_email, to_text, cc_text, date, body_text, "
                                     "body_full, att_names, extra_text FROM items WHERE id=?",
                                     (int(ref[2:]),)).fetchone()
                    if r is not None:
                        full = content_hash(bytes(r[7])) if r[7] is not None else ""
                        out[ref] = sha("e", *r[:7], full, *r[8:])
            elif ref.startswith("s:") and workspace.REF_RE.fullmatch(ref):
                if ix is None and indexdb.db_path(session_dir).exists():
                    ix = sqlite3.connect(indexdb.ro_uri(indexdb.db_path(session_dir)), uri=True, timeout=30)
                if ix is not None:
                    _, blob, tab, seg, row = ref.split(":")
                    try:
                        # a newer index may cut a sheet into its tables elsewhere: the row's own number stays
                        r = ix.execute("SELECT cells FROM sheet_rows WHERE blob=? AND tab=? AND row_no=? ORDER BY seg=? DESC LIMIT 1",
                                       (blob, int(tab), int(row), int(seg))).fetchone()
                        if r is None:           # a PDF's row
                            r = ix.execute("SELECT cells FROM doc_rows WHERE blob=? AND tab=? AND row_no=? ORDER BY seg=? DESC LIMIT 1",
                                           (blob, int(tab), int(row), int(seg))).fetchone()
                    except sqlite3.Error:
                        r = None
                    if r is not None:
                        out[ref] = content_hash(r[0] or "")
            elif ref.startswith(("result:", "turn:")) and workspace.valid_chat_id(chat):
                cm = ChatMemory.open(session_dir, chat, create=False)
                if cm is None:
                    continue
                with cm:
                    kind, _, oid = ref.partition(":")
                    if kind == "result":
                        r = cm.conn.execute("SELECT content_hash FROM results WHERE name=? AND state IN "
                                            "('ok','truncated')", (oid,)).fetchone()
                        out[ref] = r[0] if r else None
                    elif oid.isdigit():
                        t = cm.turn(int(oid))
                        out[ref] = content_hash(t.text) if t else None
    finally:
        for conn in (mail, ix):
            if conn is not None:
                conn.close()
    return out


def dataset_stamp(session_dir: Path) -> str:
    """Changes whenever the dataset (mail.db) or its index is rebuilt: an outside input of calculations over the
    dataset views (ChatMemory.log_calc(inputs=[{"name": "dataset", "hash": dataset_stamp(...)}]))."""
    parts = []
    for p in (Path(session_dir) / "mail.db", indexdb.db_path(session_dir)):
        try:
            st = p.stat()
            parts.append([p.name, st.st_size, st.st_mtime_ns])
        except OSError:
            parts.append([p.name, None, None])
    return sha("dataset", parts)[:32]


def dataset_summary(session_dir: Path) -> dict:
    """Counts that describe the dataset (no names, subjects or text): emails and their date range, other items by
    type, attachments and distinct files by type, spreadsheet tables and rows, people."""
    session_dir = Path(session_dir)
    out: dict = {}
    path = session_dir / "mail.db"
    if not path.exists():
        return out
    try:
        conn = sqlite3.connect(indexdb.ro_uri(path), uri=True, timeout=30)
    except sqlite3.Error:
        return out
    try:
        n, lo, hi = conn.execute(f"SELECT COUNT(*), MIN(date), MAX(date) FROM items i WHERE "
                                 f"{indexdb.eligible_sql('i')}").fetchone()
        out["emails"], out["first"], out["last"] = n, (lo or "")[:10], (hi or "")[:10]
        out["other_items"] = dict(conn.execute(
            "SELECT item_type, COUNT(*) FROM items WHERE dup_of IS NULL AND item_type NOT IN "
            "('mail','post','meeting','report') GROUP BY item_type ORDER BY COUNT(*) DESC LIMIT 8").fetchall())
        out["attachments"], out["files"] = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT blob) FROM attachments").fetchone()
        out["file_types"] = dict(conn.execute(
            "SELECT lower(ext), COUNT(DISTINCT blob) FROM attachments WHERE blob IS NOT NULL AND ext != '' "
            "GROUP BY lower(ext) ORDER BY COUNT(DISTINCT blob) DESC LIMIT 8").fetchall())
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    ix_path = indexdb.db_path(session_dir)
    if indexdb.readable(session_dir) and ix_path.exists():
        try:
            ix = sqlite3.connect(indexdb.ro_uri(ix_path), uri=True, timeout=30)
        except sqlite3.Error:
            return out
        try:
            out["files_read"] = ix.execute("SELECT COUNT(*) FROM att_text WHERE status='ok'").fetchone()[0]
            out["people"] = ix.execute("SELECT COUNT(*) FROM people").fetchone()[0]
            if ix.execute("SELECT 1 FROM sqlite_master WHERE name='sheet_tables'").fetchone():
                out["sheet_tables"] = ix.execute("SELECT COUNT(*) FROM sheet_tables WHERE kind='table'").fetchone()[0]
                out["sheet_rows"] = ix.execute("SELECT COUNT(*) FROM sheet_rows r JOIN sheet_tables t ON "
                                               "t.blob=r.blob AND t.tab=r.tab AND t.seg=r.seg WHERE t.kind='table' "
                                               "AND r.role IN ('data','summary')").fetchone()[0]
            if ix.execute("SELECT 1 FROM sqlite_master WHERE name='doc_rows'").fetchone():
                out["pdf_tables"] = ix.execute("SELECT COUNT(*) FROM doc_tables t JOIN doc_files d USING(blob) WHERE d.same_as IS NULL").fetchone()[0]
                out["pdf_rows"] = ix.execute("SELECT COUNT(*) FROM doc_rows r JOIN doc_files d USING(blob) WHERE r.role='data' "
                                             "AND d.same_as IS NULL").fetchone()[0]
        except sqlite3.Error:
            pass
        finally:
            ix.close()
    return out


def _dataset_line(d: dict) -> str:
    if not d:
        return "Dataset: not available yet."
    parts = [f"{d.get('emails', 0):,} emails" + (f" from {d['first']} to {d['last']}" if d.get("first") else "")]
    if d.get("other_items"):
        parts.append("other items: " + ", ".join(f"{k} {v:,}" for k, v in d["other_items"].items()))
    if d.get("attachments") is not None:
        types = ", ".join(f"{k} {v:,}" for k, v in (d.get("file_types") or {}).items())
        parts.append(f"{d['attachments']:,} attachments as {d.get('files', 0):,} distinct files"
                     + (f" ({types})" if types else ""))
    if d.get("files_read") is not None:
        parts.append(f"{d['files_read']:,} files with readable text")
    if d.get("sheet_tables") is not None:
        parts.append(f"{d['sheet_tables']:,} spreadsheet tables with {d.get('sheet_rows', 0):,} rows")
    if d.get("pdf_tables"):
        parts.append(f"{d['pdf_tables']:,} tables of PDF files with {d.get('pdf_rows', 0):,} rows (pdf_records)")
    if d.get("people") is not None:
        parts.append(f"{d['people']:,} people")
    return "Dataset (sql views emails, attachments, files, sheet_rows ...): " + "; ".join(parts) + "."


# ------------------------------------------------------------------------------------------------ the facade
def parse_id(v: str) -> tuple[str, Any] | None:
    """("fact", 12) from "fact:12"; ("result", "by_month") from "result:by_month"; None when it is not an id
    exactly as the memory prints it (no spaces, no leading zeros, no other case: "fact:01", " fact:1" and
    "result:By_Month" are not ids, so forget never acts on a near match)."""
    m = _MEM_ID.match(v) if isinstance(v, str) else None
    if not m:
        return None
    if m.group(3) is not None:
        return ("result", m.group(3))
    return (m.group(1), int(m.group(2)))


def _shown(v: Any) -> str:
    """A value as one line of text (JSON when it is plain data; Python's repr for tuples, sets, NaN, bytes...)."""
    try:
        return json.dumps(v, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return repr(v)


def _clip(s: Any, n: int) -> str:
    s = " ".join(str(s if s is not None else "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _coverage(words: list[tuple[str, bool]], body: str) -> float:
    """The share of the query's words the row has (prefix words by prefix), as FTS5 matched them."""
    if not words:
        return 0.0
    have = set(re.findall(r"\w+", unicodedata.normalize("NFKC", body).casefold()))
    n = 0
    for w, prefix in words:
        if w in have or (prefix and any(h.startswith(w) for h in have)):
            n += 1
    return n / len(words)


class Memory:
    """The memory of one session: the session store, the chats' stores, recall, the brief, fetch and forget.
    Reads never create anything; the first write creates the session's memory file."""

    def __init__(self, session_dir: Path):
        self.session_dir = Path(session_dir)
        self._store: SessionMemory | None = None
        self._chats: dict[str, ChatMemory | None] = {}

    @property
    def store(self) -> SessionMemory:
        """The session store (created when missing)."""
        if self._store is None:
            self._store = SessionMemory(self.session_dir)
            self._catch_up()
        return self._store

    def _store_or_none(self) -> SessionMemory | None:
        if self._store is None and memory_path(self.session_dir).exists():
            self._store = SessionMemory.open(self.session_dir, create=False)
            self._catch_up()
        return self._store

    def _catch_up(self) -> None:
        """Batches a crash left pending in the inbox are applied at the next open, so what was found is not lost
        and later reads see it (best effort, never waiting: a busy or full memory leaves them for the next open)."""
        store = self._store
        if store is None:
            return
        try:
            if store.conn.execute("SELECT 1 FROM inbox WHERE state='pending' LIMIT 1").fetchone():
                n = len(store.drain(busy_ms=0))     # a reader never waits for the write lock
                log.info("memory: %d pending batches applied at open", n)
        except (MemoryStoreError, sqlite3.Error):
            log.info("memory: pending batches left for later")

    def chat(self, chat_id: str, *, create: bool = False) -> ChatMemory | None:
        if not workspace.valid_chat_id(chat_id):
            return None
        cm = self._chats.get(chat_id)
        if cm is None:
            cm = ChatMemory.open(self.session_dir, chat_id, create=create)
            if cm is not None:
                self._chats[chat_id] = cm
        return cm

    def close(self) -> None:
        if self._store is not None:
            self._store.close()
            self._store = None
        for cm in self._chats.values():
            if cm is not None:
                cm.close()
        self._chats.clear()

    def __enter__(self) -> "Memory":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def submit(self, batch: Batch) -> BatchResult:
        return self.store.submit(batch)

    # -------------------------------------------------------------------------------------------- recall
    def recall(self, query: str, chat: str | None = None, limit: int = RECALL_LIMIT,
               layers: Sequence[str] | None = None) -> list[Hit]:
        """Ranked hits for free text: session-wide facts, entities and notes always; with chat, that chat's turns,
        calculations, result sets and private notes too (never another chat's). Each hit has its layer, its id
        (fetch() takes it), a one-line text and the source refs behind it."""
        match = fts_query(query)
        if match is None:
            return []
        limit = max(1, min(int(limit), MAX_RECALL))
        words = query_words(match)
        want = set(layers or LAYERS)
        chat = chat if workspace.valid_chat_id(chat) else None
        raw: list[tuple[str, int, float]] = []          # (layer, oid, score)
        snippets: dict[tuple[str, int], str] = {}
        store = self._store_or_none()
        if store is not None and want & {"fact", "entity", "note"}:
            rows = store.search(match, chat or "", limit * 3)
            raw += self._score(rows, words, snippets)
        cm = self.chat(chat) if chat else None
        if cm is not None and want & {"turn", "result", "calc"}:
            rows = [(layer, oid, bm, snip, self._chat_body(cm, layer, oid) or snip)
                    for layer, oid, bm, snip in cm.search(match, limit * 3)]
            raw += self._score(rows, words, snippets)
        # one row per record: a fact can match by its session row and by this chat's row (its private quotes)
        best: dict[tuple[str, int], float] = {}
        for layer, oid, score in raw:
            if layer in want and score > best.get((layer, oid), -1.0):
                best[(layer, oid)] = score
        raw = [(layer, oid, score) for (layer, oid), score in best.items()]
        # entity-match boost: a matched entity brings its facts along just below it
        if store is not None and "fact" in want:
            have = {(r[0], r[1]) for r in raw}
            for layer, oid, score in [r for r in raw if r[0] == "entity"]:
                for (fid,) in store.conn.execute(
                        "SELECT id FROM facts WHERE subject=? AND status IN ('asserted','derived') "
                        "ORDER BY n_evidence DESC, id LIMIT 5", (oid,)):
                    if ("fact", fid) not in have:
                        raw.append(("fact", fid, score * 0.95))
                        have.add(("fact", fid))
        raw.sort(key=lambda r: (-r[2], LAYERS.index(r[0]), r[1]))
        hits = []
        for layer, oid, score in raw:
            hit = self._hit(layer, oid, score, chat, snippets.get((layer, oid), ""))
            if hit is not None:
                hits.append(hit)
            if len(hits) >= limit:
                break
        return hits

    @staticmethod
    def _chat_body(cm: ChatMemory, layer: str, oid: int) -> str:
        r = cm.conn.execute("SELECT body FROM mem_chat_fts WHERE rowid=?",
                            (oid * 4 + CHAT_SLOT[layer],)).fetchone()
        return r[0] if r else ""

    @staticmethod
    def _score(rows, words: list[tuple[str, bool]], snippets: dict) -> list[tuple[str, int, float]]:
        """BM25 relative to the best row of the same index, blended with how many query words the row has (an
        absolute signal, so a weak best match of one index does not outrank strong matches of another), times
        the layer's weight."""
        if not rows:
            return []
        best = min(r[2] for r in rows) or -1e-9
        out = []
        for layer, oid, bm, snip, body in rows:
            rel = (bm / best) if best < 0 else 0.0
            score = LAYER_WEIGHT.get(layer, 1.0) * (0.4 * rel + 0.6 * _coverage(words, body))
            out.append((layer, oid, score))
            snippets[(layer, oid)] = snip
        return out

    def _hit(self, layer: str, oid: int, score: float, chat: str | None, snippet: str) -> Hit | None:
        store = self._store_or_none()
        cm = self.chat(chat) if chat else None
        if layer == "fact" and store is not None:
            f = store.fact(oid, evidence=20)
            if f is None or f.status not in ACTIVE:
                return None
            return Hit("fact", f.ref, score, self._fact_line(f, chat), self._fact_refs(f, chat))
        if layer == "entity" and store is not None:
            e = store.entity(oid)
            if e is None or e.status != "active":
                return None
            aka = ", ".join(a["alias"] for a in e.aliases[:5])
            return Hit("entity", e.ref, score, _clip(f"{e.name} ({e.kind})" + (f"; also {aka}" if aka else "")
                                                     + f"; {e.n_facts:,} facts", BRIEF_LINE), [])
        if layer == "note" and store is not None:
            n = store.note(oid)
            if n is None or n.status != "active" or (n.chat and n.chat != chat):
                return None
            refs = [r for r, _ in n.sources[:10]]
            more = f" (+{len(n.sources) - 10:,} more sources)" if len(n.sources) > 10 else ""
            head = f"note{' ' + n.kind if n.kind else ''}: {n.title + ': ' if n.title else ''}"
            return Hit("note", n.ref, score, _clip(head + (snippet or n.text), BRIEF_LINE) + more, refs, n.chat)
        if cm is None:
            return None
        if layer == "turn":
            t = cm.turn(oid)
            if t is None or t.status != "active":
                return None
            refs = [f"result:{x}" for x in t.refs.get("results", [])] + [
                f"{k}:{x}" for k, v in t.refs.items() if k != "results" for x in v]
            return Hit("turn", t.ref, score, _clip(f"{t.role}{NO_PROOF if t.role == 'assistant' else ''} (ask {t.ask}): {snippet or t.text}", BRIEF_LINE),
                       refs[:10], chat or "")
        if layer == "result":
            r = cm.conn.execute("SELECT name, title, columns, n_rows FROM results WHERE id=? AND state IN "
                                "('ok','truncated')", (oid,)).fetchone()
            if r is None:
                return None
            cols = json.loads(r[2] or "[]")
            return Hit("result", f"result:{r[0]}", score,
                       _clip(f"result set {r[0]}: {r[3]:,} rows" + (f" — {r[1]}" if r[1] and r[1] != r[0] else "")
                             + f"; columns: {', '.join(cols[:20])}", BRIEF_LINE), [f"result:{r[0]}"], chat or "")
        if layer == "calc":
            calc = cm.calc(oid)
            if calc is None:
                return None
            ins = ", ".join(i["name"] for i in calc.inputs) or "the dataset"
            outs = [o["name"] for o in calc.outputs if o.get("id") is not None]
            live = cm._outputs_live(calc.outputs)
            text = (f"{calc.kind} over {ins}" + (f" -> {', '.join(outs)}" if outs else "")
                    + (f" = {_clip(_shown(calc.value), 80)}" if calc.value is not None else "")
                    + (" (reusable)" if live else " (outputs changed: run again)") + f": {_clip(calc.code, 120)}")
            return Hit("calc", calc.ref, score, _clip(text, BRIEF_LINE), [f"result:{o}" for o in outs], chat or "")
        return None

    @staticmethod
    def _fact_refs(f: Fact, chat: str | None) -> list[str]:
        refs = []
        for e in f.evidence:
            if e.result and e.chat != chat:
                continue                        # another chat's table: not readable from this chat
            lab = e.label()
            if lab and lab not in refs:
                refs.append(lab)
        return refs[:10]

    @classmethod
    def _fact_line(cls, f: Fact, chat: str | None) -> str:
        unit = f" {f.unit}" if f.unit else ""
        bits = [f"{f.subject_name} ({f.subject_kind}) · {f.attribute} = {_clip(f.value, 120)}{unit}"]
        when = []
        if f.observed_at:
            when.append(f"seen {f.observed_at[:10]}")
        if f.valid_from or f.valid_to:
            when.append(f"valid {(f.valid_from or '…')[:10]} to {(f.valid_to or '…')[:10]}")
        if f.origin == "derived":
            when.append("derived, not evidence")
        if f.confidence is not None and f.confidence < CONFIRMED_AT:
            # a value its source does not hold word for word (collect's flagged cells): never read as a fact
            when.append(f"NOT CONFIRMED (confidence {f.confidence:.1f}" + (f": {_clip(f.note, 60)})" if f.note else ")"))
        if not (f.n_evidence + f.evidence_more):
            when.append("no source kept")
        if when:
            bits.append("(" + "; ".join(when) + ")")
        refs = cls._fact_refs(f, chat)
        n_other = f.n_evidence + f.evidence_more - len(refs)
        if refs:
            bits.append("evidence " + ", ".join(refs[:3]) + (f" +{n_other:,} more" if n_other > 0 else ""))
        if f.conflicts:
            bits.append("CONFLICTS with " + ", ".join(f"fact:{x}" for x in f.conflicts[:3]))
        return _clip(" ".join(bits), BRIEF_LINE)

    # -------------------------------------------------------------------------------------------- brief
    def brief(self, chat: str | None, message: str, budget_tokens: int = BRIEF_TOKENS, *, turns: bool = True) -> Brief:
        """A short text for the AI before it answers `message`, within budget_tokens (llm.estimate_tokens):
        static (what the dataset is; what memory holds; this chat's result sets with row counts) and dynamic (the
        chat's last turns and what recall finds for the message). Every line carries the ids to fetch the exact
        rows (fetch / recall / sql); lines that do not fit are counted, never silently dropped. turns=False: the
        request gives the chat's last turns itself, in full, so they are not said a second time here."""
        budget = max(MIN_BRIEF_TOKENS, int(budget_tokens))
        chat = chat if workspace.valid_chat_id(chat) else None
        ids: list[str] = []
        static_lines = ["Memory brief (exact rows: fetch these ids; search more with recall):",
                        _dataset_line(self._dataset())]
        store = self._store_or_none()
        if store is not None:
            n = store.counts()
            static_lines.append(f"Remembered for this upload: {n['facts']:,} facts about {n['entities']:,} entities"
                                + (f" ({n['conflicting_attributes']:,} with conflicting values, kept side by side)"
                                   if n["conflicting_attributes"] else "") + f"; {n['notes']:,} notes.")
        cm = self.chat(chat) if chat else None
        catalog = cm.catalog() if cm is not None else []
        result_lines = [f"- [result:{r['name']}] {r['n_rows']:,} rows"
                        + (" (cut at the safety cap)" if r["state"] == "truncated" else "")
                        + f"; columns: {', '.join(r['columns'][:12])}" + ("…" if len(r["columns"]) > 12 else "")
                        + (f" — {r['title']}" if r["title"] and r["title"] != r["name"] else "") for r in catalog]
        recent = cm.turns(last=4) if cm is not None else []
        hits = self.recall(message, chat, limit=60) if message else []

        out: list[str] = []
        left = [0]

        def fits(line: str) -> bool:
            return llm.estimate_tokens("\n".join(out + [line])) <= budget

        def add(line: str, oid: str | None = None) -> bool:
            line = _clip(line, BRIEF_LINE)
            if fits(line):
                out.append(line)
                if oid:
                    ids.append(oid)
                return True
            left[0] += 1
            return False

        static_cap = max(MIN_BRIEF_TOKENS // 2, budget // 2)
        for line in static_lines:
            if llm.estimate_tokens("\n".join(out + [_clip(line, BRIEF_LINE)])) <= static_cap:
                out.append(_clip(line, BRIEF_LINE))
            else:
                left[0] += 1
        if result_lines:
            head = f"Saved results in this chat ({len(result_lines):,}, newest first):"
            if llm.estimate_tokens("\n".join(out + [head])) > static_cap:
                left[0] += len(result_lines)
            else:
                out.append(head)
                for k, line in enumerate(result_lines):
                    if llm.estimate_tokens("\n".join(out + [_clip(line, BRIEF_LINE)])) > static_cap:
                        out.append(f"- … {len(result_lines) - k:,} older results (the chat's catalog lists them)")
                        break
                    out.append(_clip(line, BRIEF_LINE))
                    ids.append(f"result:{catalog[k]['name']}")
        static_text = "\n".join(out)
        n_static = len(out)
        shown: set[str] = set(ids)
        if recent and not turns:
            shown |= {t.ref for t in recent}
        elif recent:
            if add("Recent in this chat:"):
                for t in recent:
                    if add(f"- [{t.ref}] {t.role}{NO_PROOF if t.role == 'assistant' else ''}: {_clip(t.text, 200)}", t.ref):
                        shown.add(t.ref)
        relevant = [h for h in hits if h.id not in shown]
        if relevant and add("Relevant to this message:"):
            for h in relevant:
                if h.id in shown:
                    continue
                refs = f" [{', '.join(h.refs[:3])}]" if h.refs and h.layer not in ("fact", "result") else ""
                if add(f"- [{h.id}] {h.text}{refs}", h.id):
                    shown.add(h.id)
        if left[0]:
            note = f"(… {left[0]:,} more lines did not fit this brief: use recall to see them)"
            while out and len(out) > n_static and not fits(note):
                dropped = out.pop()
                left[0] += 1
                m = re.match(r"- \[([^\]]+)\]", dropped)
                if m and m.group(1) in ids:
                    ids.remove(m.group(1))
                note = f"(… {left[0]:,} more lines did not fit this brief: use recall to see them)"
            if fits(note):
                out.append(note)
        text = "\n".join(out)
        return Brief(text=text, tokens=llm.estimate_tokens(text), ids=ids, static=static_text,
                     dynamic="\n".join(out[n_static:]), left_out=left[0])

    def _dataset(self) -> dict:
        """dataset_summary, cached in the memory file per dataset stamp when there is one."""
        stamp = dataset_stamp(self.session_dir)
        store = self._store_or_none()
        if store is not None:
            r = store.conn.execute("SELECT value FROM meta WHERE key='dataset'").fetchone()
            if r is not None:
                try:
                    got = json.loads(r[0])
                    if got.get("stamp") == stamp:
                        return got["summary"]
                except (ValueError, AttributeError, KeyError):
                    pass
        summary = dataset_summary(self.session_dir)
        if store is not None and summary:
            try:
                with store._write(busy_ms=0) as c:      # a cache: skipped, never waited for, when the file is busy
                    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('dataset', ?)",
                              (json.dumps({"stamp": stamp, "summary": summary}),))
            except MemoryStoreError:
                pass
        return summary

    # -------------------------------------------------------------------------------------------- fetch, forget
    def fetch(self, ids: Sequence[str], chat: str | None = None, *, include_forgotten: bool = False) -> list[dict]:
        """The exact records behind ids from recall or the brief (facts with all evidence, notes with text and
        sources, turns verbatim, calculations, steps with their full results, result-set catalog rows). Chat ids
        are read from the given chat only. What one chat sees is what recall shows it: a fact's evidence from
        ANOTHER chat's result sets is left out (counted in evidence_hidden), and forgotten facts, entities, notes
        and turns are {"error": "forgotten"} unless include_forgotten (superseded facts and stale notes are
        returned, with their status)."""
        out = []
        for raw in ids:
            pid = parse_id(raw)
            if pid is None:
                out.append({"id": str(raw)[:80], "error": "not a memory id"})
                continue
            layer, oid = pid
            rec = None
            store = self._store_or_none()
            cm = self.chat(chat) if chat else None
            if layer == "fact" and store is not None:
                f = store.fact(oid, evidence=MAX_EVIDENCE_PER_FACT)
                if f is not None:
                    rec = asdict(f)
                    shown = [e for e in rec["evidence"] if not (e["result"] and e["chat"] != chat)]
                    rec["evidence_hidden"] = len(rec["evidence"]) - len(shown)
                    rec["evidence"] = shown
            elif layer == "entity" and store is not None:
                e = store.entity(oid)
                if e is not None:
                    rec = asdict(e)
                    rec["facts"] = [r[0] for r in store.conn.execute(
                        "SELECT id FROM facts WHERE subject=?" + ("" if include_forgotten else
                                                                  " AND status!='forgotten'")
                        + " ORDER BY id LIMIT 1000", (oid,))]
            elif layer == "note" and store is not None:
                n = store.note(oid)
                if n is not None and (not n.chat or n.chat == chat):
                    rec = asdict(n)
            elif cm is not None and layer == "turn":
                t = cm.turn(oid)
                rec = asdict(t) if t else None
            elif cm is not None and layer == "calc":
                c = cm.calc(oid)
                rec = asdict(c) if c else None
            elif cm is not None and layer == "step":
                s = cm.step(oid)
                rec = asdict(s) if s else None
            elif cm is not None and layer == "result":
                rec = next((r for r in cm.catalog() if r["name"] == oid), None)
            if rec is None:
                out.append({"id": f"{layer}:{oid}", "error": "not found"})
            elif rec.get("status") == "forgotten" and not include_forgotten:
                out.append({"id": f"{layer}:{oid}", "error": "forgotten"})
            else:
                rec["layer"] = layer
                rec["ref"] = f"{layer}:{oid}"
                out.append(rec)
        return out

    def more_evidence(self, fact_id: str | int, chat: str | None = None, *, offset: int = 0,
                      limit: int = 1_000) -> dict:
        """A page of a fact's evidence kept past the per-fact cap (sources only, no quotes): {"id", "refs",
        "hidden" (another chat's result rows, left out as fetch does), "total"}."""
        pid = parse_id(fact_id) if isinstance(fact_id, str) else ("fact", int(fact_id))
        if pid is None or pid[0] != "fact":
            return {"id": str(fact_id)[:80], "error": "not a fact id"}
        store = self._store_or_none()
        f = store.fact(pid[1], evidence=0) if store is not None else None
        if f is None:
            return {"id": f"fact:{pid[1]}", "error": "not found"}
        chat = chat if workspace.valid_chat_id(chat) else None
        page = store.more_evidence(pid[1], offset=offset, limit=limit)
        shown = [e.label() for e in page if not (e.result and e.chat != chat)]
        return {"id": f.ref, "refs": shown, "hidden": len(page) - len(shown), "total": f.evidence_more}

    def forget(self, ids: Sequence[str], chat: str | None = None) -> dict:
        """Forget by exact id only (fact:, entity:, note:; turn: with its chat). Nothing is matched by name or
        text: to forget "everything about X", recall it, show the ids, then forget those ids."""
        out = {"forgotten": [], "already": [], "unknown": []}
        session: list[tuple[str, int]] = []
        turns: list[int] = []
        for raw in ids:
            pid = parse_id(raw)
            if pid is None or pid[0] not in ("fact", "entity", "note", "turn"):
                out["unknown"].append(str(raw)[:80])
            elif pid[0] == "turn":
                turns.append(pid[1])
            else:
                session.append(pid)
        if session:
            store = self._store_or_none()
            if store is None:
                out["unknown"] += [f"{a}:{b}" for a, b in session]
            else:
                for k, v in store.forget(session).items():
                    out[k] += v
        if turns:
            cm = self.chat(chat) if chat else None
            if cm is None:
                out["unknown"] += [f"turn:{t}" for t in turns]
            else:
                for k, v in cm.forget_turns(turns).items():
                    out[k] += v
        return out


# ------------------------------------------------------------------------------------------------ module functions
def recall(session_dir: Path, query: str, chat: str | None = None, limit: int = RECALL_LIMIT) -> list[Hit]:
    with Memory(session_dir) as m:
        return m.recall(query, chat, limit)


def memory_brief(session_dir: Path, chat: str | None, message: str, budget_tokens: int = BRIEF_TOKENS) -> Brief:
    with Memory(session_dir) as m:
        return m.brief(chat, message, budget_tokens)


def chat_in_use(session_dir: Path, chat: str) -> bool:
    """True while an ask of the session belongs to this chat."""
    asks = Path(session_dir) / "asks"
    for ask_dir in (asks.iterdir() if asks.is_dir() else ()):
        if ask_dir.is_dir() and workspace.chat_of(ask_dir) == chat:
            return True
    return False


def drop_chat(session_dir: Path, chat: str, *, busy_ms: int | None = None) -> dict:
    """The chat is gone: remove what the session memory knows only from it (its workspace, with L5-L7, is removed by
    workspace.remove_chat_if_unused)."""
    store = SessionMemory.open(session_dir, create=False) if workspace.valid_chat_id(chat) else None
    if store is None:
        return {}
    with store:
        return store.drop_chat(chat, busy_ms=busy_ms)


def ask_removed(session_dir: Path, chat: str | None, aid: str, *, busy_ms: int = CLEANUP_WAIT_MS) -> dict:
    """An ask was deleted (sessions.delete_ask, after its folder and maybe its chat's workspace went): its turns and
    steps go; with the chat's last ask, what memory knows only from that chat goes too.

    Each clean-up is first recorded (a marker file named by ids, chatmemory.mark_pending), then run, waiting at most
    busy_ms for a busy file (another ask writing a long result set in the same chat): one that cannot run now stays
    recorded and is finished at the next open of that chat's memory (ChatMemory) or of the session's
    (SessionMemory), so it is never dropped and the delete never hangs. Returns {"ask": done|pending|none,
    "chat": done|pending|kept}."""
    out: dict[str, str] = {}
    if not workspace.valid_chat_id(chat):
        return out
    session_dir = Path(session_dir)
    # --- the ask's turns, steps and step state, in the chat's workspace (gone with the chat's folder)
    if (workspace.chat_dir(session_dir, chat) / workspace.WORKSPACE_FILE).exists():
        marker = mark_pending(session_dir, "ask", chat, aid)
        try:
            cm = ChatMemory.open(session_dir, chat, create=False)    # finishes recorded clean-ups when it can
            if cm is None:
                out["ask"] = "none"
            else:
                with cm:
                    if marker is None:
                        cm.drop_ask(aid, busy_ms=busy_ms)
                    elif marker.exists():
                        cm.finish_pending(busy_ms=busy_ms)
                out["ask"] = "pending" if marker is not None and marker.exists() else "done"
        except (MemoryStoreError, sqlite3.Error):
            out["ask"] = "pending" if marker is not None else "failed"
        if out.get("ask") == "none" and marker is not None:
            marker.unlink(missing_ok=True)
    else:
        out["ask"] = "none"
    # --- with the chat's last ask: what the session memory knows only from this chat
    if chat_in_use(session_dir, chat):
        out["chat"] = "kept"
        return out
    if not memory_path(session_dir).exists():
        out["chat"] = "done"
        return out
    marker = mark_pending(session_dir, "chat", chat)
    try:
        store = SessionMemory.open(session_dir, create=False)       # finishes recorded clean-ups when it can
        if store is None:
            out["chat"] = "done"
        else:
            with store:
                if marker is None:
                    store.drop_chat(chat, busy_ms=busy_ms)
                elif marker.exists():
                    store.finish_pending(busy_ms=busy_ms)
            out["chat"] = "pending" if marker is not None and marker.exists() else "done"
    except (MemoryStoreError, sqlite3.Error):
        out["chat"] = "pending" if marker is not None else "failed"
    if out["chat"] == "done" and marker is not None:
        marker.unlink(missing_ok=True)
    if "pending" in out.values():
        log.info("memory: clean-up of a deleted ask left pending (busy)")
    return out


def remove(session_dir: Path) -> None:
    """Remove the session's memory (the session folder's removal does this too)."""
    shutil.rmtree(memory_dir(session_dir), ignore_errors=True)


__all__ = ["Memory", "SessionMemory", "ChatMemory", "Batch", "BatchResult", "FactWrite", "Fact", "Evidence",
           "Entity", "Note", "Hit", "Brief", "IngestQueue", "MemoryStoreError", "MemoryFull", "MemoryBusy",
           "recall", "memory_brief", "fts_query", "text_key", "value_key", "content_hash", "source_hashes",
           "dataset_stamp", "dataset_summary", "parse_id", "ask_removed", "drop_chat", "chat_in_use", "remove",
           "memory_dir", "memory_path", "BRIEF_TOKENS", "LAYERS", "RELATIONS", "STATUSES"]
