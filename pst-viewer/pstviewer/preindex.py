"""Builds index.db for "Ask": attachment text, every row of every spreadsheet (sheets.py), skill tags, email types
and event words, mass-mail flags, conversations, people, candidates and every mention of a candidate. No AI is used.

Library code: build() never touches signals, the worker module or index/status.json. It writes
index/index.db.part and renames it to index.db only when everything is done."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from . import classify, conversations, cues, docsahead, documents, docworker, doctext, emlbuild, indexdb, ocr, pdftables, search, sheetdates, sheets, skills
from .textutil import (EMAIL_RE, address_fits, email_date, emails_in, loose, name_key, name_tokens, norm,
                       phones_in, signature_lines, split_quoted, strip_boilerplate, strip_subject_prefixes,
                       title_case_caps)

PASTED_BYTES, PASTED_EMAILS, PASTED_MOST = 40_000, 3, 150        # a picture in an email's text that is read: its size, in how many emails at most, how many


@dataclass(slots=True)
class PreindexOptions:
    workers: int
    doc_seconds: float
    doc_memory_gb: float
    pdf_pages: int = 6
    pdf_pages_max: int = 60
    pdf_reread_max_bytes: int = 2_000_000
    max_doc_chars: int = 200_000
    body_chars: int = 50_000
    sheet_seconds: float = 120.0    # per spreadsheet, to read every row of every sheet (sheets.read)
    ocr_seconds: float = 0.0        # > 0: pictures and scanned pages are OCR'd (when tesseract is installed),
                                    # within this many seconds per file; 0: they are recorded as not read


# Stage names passed to progress(stage, done, total), in the order they run.
STAGES = ("owner", "people", "emails", "conversations", "attachments", "sheets", "tables", "candidates", "mentions")
# Plain words for the Ask panel: "Preparing this mailbox for questions: reading attachments (40 of 120)".
STAGE_LABELS = {"owner": "finding whose mailbox this is", "people": "listing people", "emails": "reading emails",
                "conversations": "grouping conversations", "attachments": "reading attachments",
                "sheets": "reading spreadsheet rows", "tables": "reading tables in PDF files", "candidates": "finding candidates",
                "mentions": "linking candidates to emails"}

# Shared mailboxes (spec 4.1.8): left out of conversation participants and of the people directory.
ROLE_LOCALS = frozenset({"jobs", "hr", "info", "noreply", "no-reply", "careers", "recruiting", "recruitment",
                         "support", "admin", "team"})
_ORG_WORDS = re.compile(r"\b(?:inc|llc|solutions|technologies|staffing|systems|consulting|corp)\b\.?", re.I)
_SIG_SPLIT = re.compile(r"\s*(?:\||•|·|–|—|\s-\s|,\s)\s*")
_SECTION_WORDS = ("experience", "education", "skills", "summary", "certifications")
_RESUME_FILE = re.compile(r"(?:^|[^a-z])(?:resume|résumé|cv|curriculum|vitae|biodata|bio-data)(?:[^a-z]|$)", re.I)
_TRACKER_WORDS = frozenset({"name", "candidate", "consultant", "client", "vendor", "rate", "start", "status",
                            "skill", "technology"})
_MARKER_LINE = re.compile(r"^\[(?:Sheet|Slide)\b[^\]]*\]$")
_LINE_SEGMENTS = re.compile(r"\s*(?:\||•|·|\t|\s[-–—]\s)\s*")
_SUBJECT_KEYWORD = re.compile(r"\b(?:submission|profile|resume|candidate)\b[^-:–|]*[-:–|]\s*(.+)$", re.I)
_SUBJECT_SPLIT = re.compile(r"\s+[-–|]\s+|\s*\|\s*|\s*:\s+|\s*\(|\)|\s+for\s+", re.I)
_DASH_SPLIT = re.compile(r"\s+[-–|]\s+")
_UNDERSCORES = re.compile(r"_+")
_SEGMENTS = re.compile(r"[-–—|:/()\[\]]+")       # the pieces of "Topic - Client-11-06-2026- Name-02:00 PM"
_SEGMENT_TAIL = " !?.*~"
_WORDS = re.compile(r"[^\W_]+")
CHUNK = 500


@dataclass(slots=True)
class _Item:
    id: int
    date: str
    day: int                                  # date ordinal, for the 45-day rule
    parent: int | None
    thread_key: str | None
    message_id: str
    in_reply_to: str
    subject: str
    att_count: int
    newsletter: bool
    sender: int | None = None                 # pid
    participants: tuple[int, ...] = ()        # pids of From, To and Cc
    to_cc: tuple[int, ...] = ()
    n_recipients: int = 0
    has_bcc: bool = False
    doc_type: str = "other"
    cues: str = ""
    n_skills_own: int = 0
    resume_like: bool = False
    own_sha: str | None = None
    conv: str = ""


@dataclass(slots=True)
class _Person:
    email: str
    names: Counter = field(default_factory=Counter)
    n_from: int = 0
    n_to: int = 0
    first_at: str = ""
    last_at: str = ""
    pid: int = 0
    kind: str = "external"
    phones: Counter = field(default_factory=Counter)


@dataclass(slots=True)
class _Blob:
    blob: str
    ext: str
    filename: str
    size: int
    items: list[int]
    is_resume: bool = False
    skill_hits: dict[str, int] = field(default_factory=dict)   # kept for resumes only


@dataclass(slots=True)
class _Cand:
    """One sighting of a candidate, before sightings are merged."""
    name: str
    how: str                                  # resume|submission_subject|resume_sender
    item_id: int
    day: int
    emails: set[str] = field(default_factory=set)
    phones: set[str] = field(default_factory=set)
    blob: str | None = None
    pid: int | None = None
    skills: dict[str, int] = field(default_factory=dict)


class _Progress:
    """Calls progress(stage, done, total) at most once a second, plus at the start and end of each stage."""

    def __init__(self, fn: Callable[[str, int, int], None]):
        self.fn = fn
        self.stage = ""
        self.last = 0.0

    def __call__(self, stage: str, done: int, total: int) -> None:
        now = time.monotonic()
        if stage != self.stage or now - self.last >= 1.0 or done >= total:
            self.stage = stage
            self.last = now
            self.fn(stage, done, total)


class _UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, a: int) -> int:
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _write_pgids(index_dir: Path, pgids: list[int]) -> None:
    """index/preindex.json lists the live docworker process groups, so the server can stop them."""
    path = index_dir / "preindex.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"pid": os.getpid(), "pgids": list(pgids)}))
    os.replace(tmp, path)


def build(session_dir: Path, opts: PreindexOptions, progress: Callable[[str, int, int], None], *,
          on_pool: Callable[["docworker.DocPool"], None] | None = None) -> dict:
    """Build index/index.db for the session and return its stats (counts only)."""
    session_dir = Path(session_dir)
    ix_dir = indexdb.index_dir(session_dir)
    ix_dir.mkdir(parents=True, exist_ok=True)
    part = ix_dir / "index.db.part"
    for leftover in (part, part.with_name(part.name + "-journal")):
        leftover.unlink(missing_ok=True)
    conn = sqlite3.connect("file:" + urllib.parse.quote(str(part.resolve())), uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    ok = False
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        # temporary tables and sorts stay in memory: nothing from the mailbox is written outside its folder
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.executescript(indexdb.SCHEMA)
        conn.execute("ATTACH DATABASE ? AS m", (indexdb.ro_uri(session_dir / "mail.db"),))
        stats = _Builder(conn, session_dir, opts, _Progress(progress), on_pool).run()
        conn.commit()
        conn.execute("DETACH DATABASE m")
        ok = True
    finally:
        conn.close()
        if not ok:
            part.unlink(missing_ok=True)
    os.replace(part, ix_dir / "index.db")
    return stats


class _Builder:
    def __init__(self, conn: sqlite3.Connection, session_dir: Path, opts: PreindexOptions,
                 progress: _Progress, on_pool: Callable[["docworker.DocPool"], None] | None):
        self.db = conn
        self.session_dir = session_dir
        self.blobs_dir = session_dir / "blobs"
        self.opts = opts
        self.progress = progress
        self.on_pool = on_pool
        self.started = time.monotonic()
        self.owner_email = ""
        self.owner_domain = ""
        self.owner_free = False
        self.owner_names: list[str] = []
        self.items: dict[int, _Item] = {}
        self.people: dict[str, _Person] = {}
        self.by_pid: dict[int, _Person] = {}
        self.blobs: dict[str, _Blob] = {}
        self.sheet_unreadable: dict[str, str] = {}   # blob -> ext of spreadsheets no reader here can open (.numbers)
        # OCR time per file: only when OCR is wanted and a tesseract program is there (ocr.py)
        self.ocr_seconds = float(opts.ocr_seconds) if opts.ocr_seconds > 0 and ocr.binary() else 0.0
        self.cands: list[dict] = []             # final candidates; cid = position + 1
        self.cand_blobs: list[list[str]] = []   # resume blobs of each final candidate
        self.mentioned: set[int] = set()
        self.stats: dict = {}

    def run(self) -> dict:
        self._owner()
        self._people()
        self._emails()
        self._conversations()
        self._attachments()
        self._candidates()
        self._mentions()
        self._finish()
        return self.stats

    def _eligible_rows(self, columns: str) -> Iterator[list[sqlite3.Row]]:
        """Eligible items in chunks, in id order (a chunk is read completely before it is used)."""
        last = -1
        while True:
            rows = self.db.execute(
                f"SELECT {columns} FROM m.items WHERE id > ? AND {indexdb.ELIGIBLE_SQL} ORDER BY id LIMIT ?",
                (last, CHUNK)).fetchall()
            if not rows:
                return
            last = rows[-1][0]
            yield rows

    # ---------------------------------------------------------------------------------------------- owner
    def _owner(self) -> None:
        self.progress("owner", 0, 1)
        email = ""
        row = self.db.execute("SELECT value FROM m.meta WHERE key='stats'").fetchone()
        if row and row[0]:
            try:
                email = str(json.loads(row[0]).get("owner_email") or "")
            except (ValueError, AttributeError):
                email = ""
        if not email:
            row = self.db.execute(
                "SELECT lower(sender_email), COUNT(*) n FROM m.items WHERE direction='sent' AND sender_email LIKE '%@%' "
                "GROUP BY 1 ORDER BY n DESC LIMIT 1").fetchone()
            email = row[0] if row else ""
        self.owner_email = email.strip().lower()
        self.owner_domain = self.owner_email.rsplit("@", 1)[1] if "@" in self.owner_email else ""
        self.owner_free = classify.is_public_domain(self.owner_domain)
        names: list[str] = []
        if self.owner_domain and not self.owner_free:
            names.append(loose(self.owner_domain.split(".")[0]))
        names.extend(self._owner_org_lines())
        seen: set[str] = set()
        for n in names:
            key = loose(n)
            if key and key not in seen:
                seen.add(key)
                self.owner_names.append(n)
        self.progress("owner", 1, 1)

    def _owner_org_lines(self) -> list[str]:
        """Up to 3 organisation names (Inc, LLC, Solutions ...) seen most often in the owner side's
        signatures, each also without its suffix ("Acme Talent LLC", "Acme Talent")."""
        if not self.owner_email:
            return []
        if self.owner_free:
            where, arg = "lower(sender_email) = ?", self.owner_email
        else:
            where, arg = "lower(sender_email) LIKE ?", "%@" + self.owner_domain
        rows = self.db.execute(f"SELECT body_text, body_full FROM m.items WHERE {indexdb.ELIGIBLE_SQL} AND {where} "
                               "ORDER BY date DESC LIMIT 400", (arg,)).fetchall()
        counts: Counter = Counter()
        for r in rows:
            own = split_quoted(emlbuild.full_text(r)[:self.opts.body_chars])[0]
            found: set[str] = set()
            for line in signature_lines(own):
                for seg in _SIG_SPLIT.split(line):
                    seg = " ".join(seg.strip(" .;:").split())
                    if _ORG_WORDS.search(seg) and 3 <= len(seg) <= 80 and "@" not in seg:
                        found.add(seg)
            counts.update(found)
        need = 2 if len(rows) >= 5 else 1
        out: list[str] = []
        for line, n in counts.most_common(3):
            if n < need:
                break
            out.append(line)
            short = _ORG_WORDS.sub("", line).strip(" ,.")
            if short and short != line and len(loose(short)) >= 4:
                out.append(short)
        return out

    # --------------------------------------------------------------------------------------------- people
    def _kind(self, email: str) -> str:
        local, _, domain = email.partition("@")
        if email == self.owner_email:
            return "owner"
        if local in ROLE_LOCALS:
            return "role"
        if domain == self.owner_domain and not self.owner_free:
            return "internal"
        if classify.is_public_domain(domain):
            return "freemail"
        return "external"

    def _person(self, email: str | None) -> _Person | None:
        email = (email or "").strip().strip("<>'\"").lower()
        if not email or "@" not in email or not EMAIL_RE.fullmatch(email):
            return None
        p = self.people.get(email)
        if p is None:
            p = self.people[email] = _Person(email)
        return p

    @staticmethod
    def _seen(p: _Person, name: str | None, date: str) -> None:
        name = " ".join((name or "").strip().strip("'\"").split())
        if name and "@" not in name and name.lower() != p.email:
            p.names[name] += 1
        if date:
            if not p.first_at or date < p.first_at:
                p.first_at = date
            if not p.last_at or date > p.last_at:
                p.last_at = date

    def _people(self) -> None:
        total = self.db.execute(f"SELECT COUNT(*) FROM m.items WHERE {indexdb.ELIGIBLE_SQL}").fetchone()[0]
        self.stats["items"] = total
        self.progress("people", 0, total)
        roles: list[tuple[str, int, str]] = []                 # (email, item_id, role)
        addresses: dict[int, tuple[str | None, list[str], list[str]]] = {}   # item -> (sender, from+to+cc, to+cc)
        done = 0
        for rows in self._eligible_rows("id, date, parent_item_id, thread_key, message_id, in_reply_to, subject, "
                                        "sender_email, sender_name, att_count, tags"):
            ids = [r["id"] for r in rows]
            recips: dict[int, list[sqlite3.Row]] = defaultdict(list)
            for rr in self.db.execute(f"SELECT item_id, kind, name, email FROM m.recipients "
                                      f"WHERE item_id IN ({','.join('?' * len(ids))})", ids):
                recips[rr["item_id"]].append(rr)
            for r in rows:
                date = r["date"] or ""
                try:
                    tags = json.loads(r["tags"] or "[]")
                except ValueError:
                    tags = []
                it = _Item(id=r["id"], date=date, day=email_date(date).toordinal(), parent=r["parent_item_id"],
                           thread_key=r["thread_key"], message_id=conversations.message_id(r["message_id"]),
                           in_reply_to=conversations.message_id(r["in_reply_to"]), subject=r["subject"] or "",
                           att_count=r["att_count"] or 0, newsletter="newsletter" in tags)
                sender = self._person(r["sender_email"])
                parts: list[str] = []
                to_cc: list[str] = []
                if sender is not None:
                    sender.n_from += 1
                    self._seen(sender, r["sender_name"], date)
                    roles.append((sender.email, it.id, "from"))
                    parts.append(sender.email)
                counted: set[str] = set()
                for rr in recips.get(it.id, ()):
                    kind = (rr["kind"] or "").lower()
                    if rr["email"] or rr["name"]:
                        it.n_recipients += 1
                    if kind == "bcc":
                        it.has_bcc = True
                    p = self._person(rr["email"])
                    if p is None:
                        continue
                    if p.email not in counted:
                        counted.add(p.email)
                        p.n_to += 1
                    self._seen(p, rr["name"], date)
                    roles.append((p.email, it.id, kind if kind in ("to", "cc", "bcc") else "to"))
                    if kind in ("to", "cc"):
                        parts.append(p.email)
                        to_cc.append(p.email)
                addresses[it.id] = (sender.email if sender else None, parts, to_cc)
                self.items[it.id] = it
            done += len(rows)
            self.progress("people", done, total)

        for pid, email in enumerate(sorted(self.people), 1):
            p = self.people[email]
            p.pid = pid
            p.kind = self._kind(email)
            self.by_pid[pid] = p
        for item_id, (sender, parts, to_cc) in addresses.items():
            it = self.items[item_id]
            it.sender = self.people[sender].pid if sender else None
            it.participants = tuple(self.people[e].pid for e in parts)
            it.to_cc = tuple(self.people[e].pid for e in to_cc)
        self.db.executemany("INSERT INTO person_items(pid, item_id, role) VALUES(?,?,?)",
                            ((self.people[e].pid, i, role) for e, i, role in roles))
        self.db.commit()
        self.stats["people"] = len(self.people)

    def _write_people(self) -> None:
        rows = []
        for p in self.by_pid.values():
            names = [n for n, _ in p.names.most_common(10)]
            name = names[0] if names else ""
            rows.append((p.pid, p.email, name, json.dumps(names), name_key(name), p.email.rsplit("@", 1)[1], p.kind,
                         json.dumps([ph for ph, _ in p.phones.most_common(3)]), p.n_from, p.n_to,
                         p.first_at or None, p.last_at or None))
        self.db.executemany("INSERT INTO people(pid, email, name, names, name_key, domain, kind, phones, n_from, n_to, "
                            "first_at, last_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        self.db.commit()

    # --------------------------------------------------------------------------------------------- emails
    def _emails(self) -> None:
        """One pass over the text of every eligible email: its type and event words, the skills in its subject
        and own words (signature excluded), the addresses and phones in it (for candidate mentions), and the
        phones in its sender's signature."""
        total = len(self.items)
        self.progress("emails", 0, total)
        self.db.execute("CREATE TEMP TABLE contacts(item_id INTEGER, value TEXT, part TEXT)")
        done = 0
        skill_rows = 0
        for rows in self._eligible_rows("id, subject, body_text, body_full"):
            skill_batch: list[tuple] = []
            contact_batch: list[tuple] = []
            for r in rows:
                it = self.items[r["id"]]
                own_raw, quoted = split_quoted(emlbuild.full_text(r)[:self.opts.body_chars])
                own = strip_boilerplate(own_raw)
                sig = signature_lines(own)
                it.doc_type = cues.doc_type_of(it.subject, own, newsletter=it.newsletter)
                found_cues = cues.cues_in(own)
                it.cues = ",".join(e for e in cues.EVENTS if e in found_cues)
                own_skills = skills.scan_detail(_without_signature(own, sig))
                it.n_skills_own = len(own_skills)
                it.resume_like = _resume_like_body(own)
                lo = loose(own)
                it.own_sha = hashlib.sha1(lo[:4000].encode()).hexdigest() if len(lo) >= 20 else None
                for source, found in (("subject", skills.scan_detail(it.subject)), ("body", own_skills)):
                    skill_batch.extend((it.id, fam, source, None, hits, first) for fam, (hits, first) in found.items())
                for part, text in (("subject", it.subject), ("own", own), ("quoted", quoted)):
                    contact_batch.extend((it.id, v, part) for v in (*emails_in(text), *phones_in(text)))
                if it.sender is not None and sig:
                    self.by_pid[it.sender].phones.update(phones_in("\n".join(sig)))
            self.db.executemany("INSERT INTO item_skills(item_id, family, source, blob, hits, first_term) "
                                "VALUES(?,?,?,?,?,?)", skill_batch)
            self.db.executemany("INSERT INTO temp.contacts VALUES(?,?,?)", contact_batch)
            self.db.commit()
            skill_rows += len(skill_batch)
            done += len(rows)
            self.progress("emails", done, total)
        self._write_people()
        self.stats["skill_tags"] = skill_rows

    # -------------------------------------------------------------------------------------- conversations
    def _conversations(self) -> None:
        total = len(self.items)
        self.progress("conversations", 0, total)
        top_level = [it for it in self.items.values() if self._top_parent(it) is None]
        # the ids of the emails before it, for one whose In-Reply-To is missing or leads nowhere
        known = {it.message_id for it in top_level if it.message_id}
        before: dict[int, tuple[str, ...]] = {}
        for (item_id, headers) in self.db.execute("SELECT id, headers FROM m.items WHERE headers LIKE '%references:%'"):
            it = self.items.get(item_id)
            if it is not None and it.in_reply_to not in known:
                before[item_id] = conversations.references(headers)
        kinds = {p.pid: p.kind for p in self.by_pid.values()}
        found, how = conversations.group(
            (conversations.Mail(it.id, it.date, it.day, it.subject, it.thread_key or "", it.message_id, it.in_reply_to, before.get(it.id, ()), it.sender,
                                frozenset(it.to_cc), frozenset(it.participants)) for it in top_level),
            common=lambda p: kinds.get(p) in ("owner", "role"), colleague=lambda p: kinds.get(p) == "internal")
        for it in top_level:
            it.conv = found[it.id]
        self.stats["conversation_links"] = how
        for it in self.items.values():
            top = self._top_parent(it)
            if top is not None:
                it.conv = top.conv         # an attached email belongs to its parent's conversation
        self.stats["conversations"] = len({it.conv for it in self.items.values()})
        self.db.executemany(
            "INSERT INTO item_flags(item_id, mass, mass_reasons, n_recipients, n_skills_own, resume_like_body, "
            "doc_type, cues, conv) VALUES(?,?,?,?,?,?,?,?,?)",
            ((it.id, 0, "", it.n_recipients, it.n_skills_own, int(it.resume_like), it.doc_type, it.cues, it.conv)
             for it in self.items.values()))
        self.db.commit()
        self.progress("conversations", total, total)

    def _top_parent(self, it: _Item) -> _Item | None:
        """The eligible top-level email an attached email sits in, or None for a top-level email."""
        cur = it
        for _ in range(20):
            parent = self.items.get(cur.parent) if cur.parent is not None else None
            if parent is None:
                break
            cur = parent
        return cur if cur is not it else None

    # ---------------------------------------------------------------------------------------- attachments
    def _pasted(self, have: set[str]) -> list:
        """Pictures that stand in an email's text and may say something: a screenshot of a letter ("see my details here"), not the logo under every
        email (small, or in many emails). The newest PASTED_MOST: reading one takes a second or two."""
        rows = self.db.execute(
            f"""SELECT a.blob, a.ext, a.filename, a.size, a.item_id, i.date FROM m.attachments a JOIN m.items i ON i.id = a.item_id
                WHERE a.blob IS NOT NULL AND a.inline = 1 AND a.kind = 'image' AND a.size >= ? AND {indexdb.eligible_sql('i')}""", (PASTED_BYTES,)).fetchall()
        where: dict[str, dict[int, object]] = {}
        for r in rows:
            where.setdefault(r["blob"], {}).setdefault(r["item_id"], r)
        some = [list(x.values()) for blob, x in where.items() if blob not in have and len(x) <= PASTED_EMAILS]
        some.sort(key=lambda x: max(str(r["date"] or "") for r in x), reverse=True)
        self.stats["pasted_pictures"] = len(some)
        return [r for x in some[:PASTED_MOST] for r in x]

    def _attachments(self) -> None:
        rows = self.db.execute(
            f"""SELECT a.blob, a.ext, a.filename, a.size, a.item_id FROM m.attachments a JOIN m.items i ON i.id = a.item_id
                WHERE a.blob IS NOT NULL AND a.inline = 0 AND {indexdb.eligible_sql('i')}
                ORDER BY a.blob, a.item_id""").fetchall()
        rows += self._pasted({r["blob"] for r in rows})
        # every attachment file gets an att_text row: one no reader here can open is stored with its status
        # (unsupported, image, ...) so it is counted and reported (readability.py), never left out quietly
        for r in rows:
            ext = ext_of(r["ext"], r["filename"])
            if ext in sheets.UNREADABLE_EXTS:
                self.sheet_unreadable[r["blob"]] = ext
            b = self.blobs.get(r["blob"])
            if b is None:
                self.blobs[r["blob"]] = _Blob(r["blob"], ext, r["filename"] or "", r["size"] or 0, [r["item_id"]])
            elif r["item_id"] not in b.items:
                b.items.append(r["item_id"])
        total = len(self.blobs)
        self.progress("attachments", 0, total)
        self.db.execute("CREATE TEMP TABLE blob_contacts(blob TEXT, value TEXT)")
        statuses: Counter = Counter()
        if total:
            n = self.opts.workers if self.opts.workers > 0 else min(2, os.cpu_count() or 1)
            ix_dir = indexdb.index_dir(self.session_dir)
            tmp = ix_dir / "reading"
            shutil.rmtree(tmp, ignore_errors=True)               # what a reader killed before this left
            tmp.mkdir(mode=0o700)
            pool = docworker.DocPool(n, self.opts.doc_seconds, self.opts.doc_memory_gb, lambda pgids: _write_pgids(ix_dir, pgids), tmp)
            try:
                if self.on_pool is not None:
                    self.on_pool(pool)
                done = 0
                for b, result in _ordered_map(lambda b: (b, self._read_blob(pool, b)), list(self.blobs.values()), n):
                    self._store_blob(b, result)
                    statuses[result.status] += 1
                    done += 1
                    if done % 50 == 0:
                        self.db.commit()
                    self.progress("attachments", done, total)
                self._attachments_done(statuses, total)
                self._sheets(pool)          # while the document readers are still there
                self._tables(pool, n)
            finally:
                pool.close()
                shutil.rmtree(tmp, ignore_errors=True)
        else:
            self._attachments_done(statuses, total)
            self._sheets(None)
        self.stats["sheet_dates_put_right"] = sheetdates.put_right(self.db)
        self.db.execute("INSERT INTO fts_att(fts_att) VALUES('rebuild')")
        self.db.commit()

    def _attachments_done(self, statuses: Counter, total: int) -> None:
        self.db.commit()
        self.stats["attachments"] = total
        self.stats["att_status"] = dict(statuses)
        self.stats["resumes"] = sum(1 for b in self.blobs.values() if b.is_resume)
        self.progress("attachments", total, total)

    def _read_blob(self, pool: docworker.DocPool, b: _Blob) -> doctext.DocResult:
        """Runs on a pool thread. What was read while the mailbox itself was still being read (docsahead.py) is not read again."""
        return docsahead.kept(self.session_dir, b, self.opts)[0] or read_blob(pool, b, self.opts, self.ocr_seconds, self.blobs_dir)

    @staticmethod
    def _read_again(pool: docworker.DocPool, b: _Blob, o: PreindexOptions, ocr_limit: float, path: Path) -> doctext.DocResult:
        """A PDF is read up to pdf_pages first; one that does not look like a resume, is small enough and has more pages is read again
        up to pdf_pages_max."""
        # OCR time is given only to a file that may need it (a picture, a PDF, a file that may hold pictures), so
        # an ordinary file keeps the plain time limit. A PDF is first read without OCR; OCR runs in one read
        # only: the second one, when the first found scanned pages (or the PDF is read again for more pages).
        ocr_seconds = ocr_limit if ocr_limit and doctext.may_use_ocr(path, b.ext) else 0.0
        pdf_first = b.ext == "pdf" and ocr_seconds > 0
        result = pool.extract(path, b.ext, limit=o.max_doc_chars, pdf_pages=o.pdf_pages,
                              ocr_seconds=0.0 if pdf_first else ocr_seconds)
        deeper = (b.ext == "pdf" and result.status == "truncated" and result.pages_read >= o.pdf_pages
                  and b.size <= o.pdf_reread_max_bytes and o.pdf_pages_max > o.pdf_pages
                  and _resume_signals(b.filename, b.ext, result) < 3)
        scans = pdf_first and (result.status == "scanned" or (result.note or "").startswith("scanned_pages:"))
        if deeper or scans:
            more = deeper or (result.pages_read >= o.pdf_pages and b.size <= o.pdf_reread_max_bytes)
            again = pool.extract(path, b.ext, limit=o.max_doc_chars,
                                 pdf_pages=o.pdf_pages_max if more else o.pdf_pages, ocr_seconds=ocr_seconds)
            if again.status in doctext.OK_STATUSES:
                result = again
        return result

    def _store_blob(self, b: _Blob, result: doctext.DocResult) -> None:
        text = result.whole()               # a spreadsheet's hidden sheets and the rows past the text are named under it
        b.is_resume = bool(text) and _resume_signals(b.filename, b.ext, result) >= 3
        is_tracker = b.ext in sheets.EXTS and bool(text) and _is_tracker(text)
        found = skills.scan_detail(text) if text else {}
        if b.is_resume:
            b.skill_hits = {f: h for f, (h, _first) in found.items()}
        self.db.execute(
            "INSERT INTO att_text(blob, ext, filename, status, chars, pages_read, hidden_text, is_resume, is_tracker, "
            "note, text, pages_total) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (b.blob, b.ext, b.filename, result.status, len(text), result.pages_read, int(result.hidden_text),
             int(b.is_resume), int(is_tracker), (result.note or "")[:40] or None, text or None,
             result.pages_total or None))
        if found:
            self.db.executemany(
                "INSERT INTO item_skills(item_id, family, source, blob, hits, first_term) VALUES(?,?,?,?,?,?)",
                ((item_id, fam, "attachment", b.blob, hits, first) for item_id in b.items
                 for fam, (hits, first) in found.items()))
        if text:
            self.db.executemany("INSERT INTO temp.blob_contacts VALUES(?,?)",
                                ((b.blob, v) for v in {*emails_in(text), *phones_in(text)}))

    # -------------------------------------------------------------------------------------- spreadsheet rows
    def _sheets(self, pool: docworker.DocPool | None) -> None:
        """Every row of every sheet of each distinct spreadsheet attachment into sheet_tabs/sheet_rows, one sheet
        at a time (a document reader reads the file; see sheets.read). No character cap: the 200,000-character
        att_text is for search and the AI's reading, these rows are for exhaustive lists. A file that could not
        be read, fully or at all, gets a tab -1 row saying why, so it is never missing without a reason."""
        todo = [b for b in self.blobs.values() if b.ext in sheets.EXTS]
        total = len(todo) + len(self.sheet_unreadable)
        started = time.monotonic()
        self.progress("sheets", 0, total)
        tabs = rows = 0
        segments = [0, 0, 0, 0]        # segments, tables, tabs with more than one table, rows in text segments
        statuses: Counter = Counter()
        done = 0
        for blob, ext in sorted(self.sheet_unreadable.items()):
            self._store_sheet_file(blob, "unsupported", ext)
            statuses["unsupported"] += 1
            done += 1
        for b in todo:
            path = emlbuild.blob_path(self.blobs_dir, b.blob)
            got: list[int] = [0, 0]

            def on_tab(tab: sheets.Tab, blob: str = b.blob, got: list[int] = got) -> None:
                if not self._store_tab(blob, tab):
                    statuses["failed"] += 1
                    got[0] += 1
                    return
                statuses[tab.status] += 1
                got[0] += 1
                got[1] += tab.n_rows
                segments[0] += len(tab.segments)
                segments[1] += tab.n_tables
                segments[2] += tab.n_tables > 1
                segments[3] += sum(s.n_rows for s in tab.segments if s.kind == "text")

            if path is None:
                book = sheets.Workbook("failed", note="missing")
            elif pool is None:
                book = sheets.read(path, b.ext, on_tab=on_tab)
            else:
                book = pool.sheets(path, b.ext, on_tab, seconds=self.opts.sheet_seconds)
            tabs += got[0]
            rows += got[1]
            if book.status in sheets.FILE_FAILURES or not got[0]:
                self._store_sheet_file(b.blob, book.status if book.status != "ok" else "empty", book.note)
                statuses[book.status if book.status in sheets.FILE_FAILURES else "empty"] += 1
            self.db.commit()
            done += 1
            self.progress("sheets", done, total)
        self.db.commit()
        self.stats["sheet_files"] = total
        self.stats["sheet_tabs"] = tabs
        self.stats["sheet_rows"] = rows
        self.stats["sheet_segments"] = segments[0]
        self.stats["sheet_tables"] = segments[1]
        self.stats["sheet_multi_table_tabs"] = segments[2]
        self.stats["sheet_text_rows"] = segments[3]
        self.stats["sheet_status"] = dict(statuses)
        self.stats["sheet_seconds"] = round(time.monotonic() - started, 1)
        self.progress("sheets", total, total)

    def _store_tab(self, blob: str, tab: sheets.Tab) -> bool:
        """One sheet: its sheet_tabs row, a sheet_tables row per table or text block, and every non-empty row.
        Plain INSERTs: a (seg, row_no) given twice must never overwrite one part of a row with another (cells lost
        with no word). If it happens anyway the sheet's rows are taken back and its tab says failed/duplicate_rows
        (False), so it is reported rather than stored with cells missing."""
        self.db.execute("SAVEPOINT sheet_tab")
        try:
            self.db.execute(
                "INSERT INTO sheet_tabs(blob, tab, name, hidden, header_row, header, title, n_rows, status, "
                "note, repeated_headers, n_tables) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (blob, tab.index, tab.name, int(tab.hidden), tab.header_row, _json_list(tab.header),
                 tab.title or None, tab.n_rows, tab.status, tab.note or None, tab.repeated_headers, tab.n_tables))
            for s in tab.segments:
                self.db.execute(
                    "INSERT INTO sheet_tables(blob, tab, seg, kind, first_row, last_row, first_col, last_col, "
                    "header_row, header, title, n_rows, repeated_headers) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (blob, tab.index, s.seg, s.kind, s.first_row, s.last_row, s.first_col, s.last_col, s.header_row,
                     _json_list(s.header), s.title or None, s.n_rows, s.repeated_headers))
                self.db.executemany(
                    "INSERT INTO sheet_rows(blob, tab, seg, row_no, role, cells, row_hash) VALUES(?,?,?,?,?,?,?)",
                    ((blob, tab.index, s.seg, row_no, role, _json_list(cells), sheets.row_hash(cells))
                     for row_no, cells, role in s.rows))
        except sqlite3.IntegrityError:
            self.db.execute("ROLLBACK TO sheet_tab")
            self.db.execute("RELEASE sheet_tab")
            self.db.execute(
                "INSERT OR REPLACE INTO sheet_tabs(blob, tab, name, hidden, header_row, header, title, n_rows, "
                "status, note, repeated_headers, n_tables) VALUES(?,?,?,?,0,'[]',NULL,0,'failed','duplicate_rows',0,0)",
                (blob, tab.index, tab.name, int(tab.hidden)))
            return False
        self.db.execute("RELEASE sheet_tab")
        return True

    # -------------------------------------------------------------------------------------- the tables of PDF files
    def _tables(self, pool: docworker.DocPool, workers: int) -> None:
        """The tables and fields of every PDF (pdftables.py). A PDF that could not be read has its row in doc_files with the reason; one whose
        words are the same as another's (a document saved twice) names the one it repeats, and is not counted twice."""
        todo = [b for b in self.blobs.values() if b.ext == "pdf"]
        started = time.monotonic()
        self.progress("tables", 0, len(todo))
        statuses: Counter = Counter()
        n = [0, 0, 0]

        def one(b: _Blob) -> tuple[_Blob, pdftables.Book]:
            return b, docsahead.kept(self.session_dir, b, self.opts)[1] or read_tables(pool, b, self.opts, self.blobs_dir)

        for done, (b, book) in enumerate(_ordered_map(one, todo, workers), 1):
            for k, v in enumerate(self._store_tables(b, book)):
                n[k] += v
            statuses[book.status] += 1
            if done % 50 == 0:
                self.db.commit()
            self.progress("tables", done, len(todo))
        self.db.create_function("whole_words", 1, _words_hash, deterministic=True)
        self.db.execute("CREATE TEMP TABLE same_words AS SELECT t.blob AS blob, first_value(t.blob) OVER (PARTITION BY whole_words(t.text), "
                        "t.pages_total ORDER BY d.first_at, t.blob) AS kept FROM att_text t JOIN doc_files d ON d.blob = t.blob WHERE t.status = 'ok' "
                        "AND t.chars >= ? AND COALESCE(t.note, '') = ''", (SAME_WORDS_CHARS,))
        self.db.execute("UPDATE doc_files SET same_as = (SELECT s.kept FROM temp.same_words s WHERE s.blob = doc_files.blob AND s.kept <> s.blob)")
        self.db.execute("DROP TABLE temp.same_words")
        self.stats["documents"] = documents.store(self.db, "m.", indexdb.eligible_sql("i"))
        self.db.commit()
        self.stats.update(doc_files=len(todo), doc_tables=n[0], doc_rows=n[1], doc_fields=n[2], doc_status=dict(statuses),
                          doc_seconds=round(time.monotonic() - started, 1),
                          doc_copies=self.db.execute("SELECT COUNT(*) FROM doc_files WHERE same_as IS NOT NULL").fetchone()[0])
        self.progress("tables", len(todo), len(todo))

    def _store_tables(self, b: _Blob, book: pdftables.Book) -> tuple[int, int, int]:
        seg: Counter = Counter()
        rows = 0
        for t in book.tables:
            tab, k = t.page - 1, seg[t.page]
            seg[t.page] += 1
            self.db.execute("INSERT INTO doc_tables(blob, tab, seg, header, header_row, title, n_rows, note, checked) VALUES(?,?,?,?,?,?,?,?,?)",
                            (b.blob, tab, k, _json_list(t.header), t.header_row, t.title or None, sum(r[2] in ("data", "summary") for r in t.rows),
                             t.note or None, t.check or None))
            used: set[int] = set()
            for no, cells, role in t.rows:
                while no in used:               # two rows of one line: each keeps a number of its own, none is lost
                    no += 1
                used.add(no)
                self.db.execute("INSERT INTO doc_rows(blob, tab, seg, row_no, role, cells) VALUES(?,?,?,?,?,?)",
                                (b.blob, tab, k, no, role, _json_list(cells)))
            rows += len(t.rows)
        self.db.executemany("INSERT INTO doc_fields(blob, tab, n, line, label, value) VALUES(?,?,?,?,?,?)",
                            ((b.blob, f.page - 1, k, f.line, f.label, f.value) for k, f in enumerate(book.fields)))
        first = self.db.execute("SELECT min(i.date) FROM m.attachments a JOIN m.items i ON i.id = a.item_id WHERE a.blob = ? AND "
                                + indexdb.eligible_sql("i"), (b.blob,)).fetchone()[0]
        self.db.execute("INSERT INTO doc_files(blob, status, note, pages, pages_total, unplaced, n_tables, n_rows, n_fields, first_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)", (b.blob, book.status, book.note or None, book.pages, book.pages_total, book.unplaced,
                                                       len(book.tables), rows, len(book.fields), first))
        return len(book.tables), rows, len(book.fields)

    def _store_sheet_file(self, blob: str, status: str, note: str) -> None:
        """The tab -1 row of a spreadsheet that could not be read (status says why; note is a short code)."""
        self.db.execute(
            "INSERT OR REPLACE INTO sheet_tabs(blob, tab, name, hidden, header_row, header, title, n_rows, status, "
            "note, repeated_headers, n_tables) VALUES(?,?,'',0,0,'[]',NULL,0,?,?,0,0)",
            (blob, indexdb.SHEET_FILE_TAB, status, (note or "")[:40] or None))

    def _att_text(self, blob: str) -> str:
        row = self.db.execute("SELECT text FROM att_text WHERE blob=?", (blob,)).fetchone()
        return (row[0] or "") if row else ""

    # ----------------------------------------------------------------------------------------- candidates
    def _candidates(self) -> None:
        resumes = [b for b in self.blobs.values() if b.is_resume]
        total = len(resumes) + len(self.items)
        self.progress("candidates", 0, total)
        records: list[_Cand] = []
        own_side_phones = {ph for p in self.by_pid.values() if p.kind in ("owner", "internal") for ph in p.phones}
        for k, b in enumerate(resumes, 1):
            records.extend(self._resume_candidates(b, own_side_phones))
            self.progress("candidates", k, total)
        _drop_shared_contacts(records)
        conv_people: dict[str, set[int]] = defaultdict(set)
        for it in self.items.values():
            conv_people[it.conv].update(it.participants)
        for k, it in enumerate(self.items.values(), len(resumes) + 1):
            name = _subject_name(it.subject)
            if name:
                own = self._own_address(name, conv_people.get(it.conv, set()))
                records.append(_Cand(name=name, how="submission_subject", item_id=it.id, day=it.day,
                                     emails={own.email} if own else set(), pid=own.pid if own else None))
            else:
                found = self._subject_person(it, conv_people.get(it.conv, set()))
                if found:
                    records.append(_Cand(name=found[0], how="submission_subject", item_id=it.id, day=it.day,
                                         emails={found[1].email}, pid=found[1].pid))
            if k % 1000 == 0:
                self.progress("candidates", k, total)
        self._merge(records)
        self.db.executemany(
            "INSERT INTO candidates(cid, name, name_key, emails, phones, how, blob, item_id, pid, skills, ambiguous) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ((cid, c["name"], c["name_key"], json.dumps(c["emails"]), json.dumps(c["phones"]), c["how"], c["blob"],
              c["item_id"], c["pid"], json.dumps(c["skills"]), int(c["ambiguous"]))
             for cid, c in enumerate(self.cands, 1)))
        self.db.commit()
        self.stats["candidates"] = len(self.cands)
        self.stats["ambiguous"] = sum(1 for c in self.cands if c["ambiguous"])
        self.progress("candidates", total, total)

    def _subject_person(self, it: _Item, pids: set[int]) -> tuple[str, _Person] | None:
        """The person a subject such as "Support Confirmation - Northwind-11-06-2026- Kavya Rao-02:00 PM" is
        about, and their own address: a piece of the subject that reads as a name, when exactly one person of
        the conversation writes from a personal address that is theirs (shown with that name, or with no name
        and an address that spells it). A company name that reads like a person's ("Harlow Bennett") has no
        such address, so it is never taken."""
        if not pids:
            return None
        names = {n for n in (cues.name_like(seg.strip(_SEGMENT_TAIL))
                             for seg in _SEGMENTS.split(strip_subject_prefixes(it.subject or ""))) if n}
        if not names:
            return None
        hits = [(name, own) for name in names if (own := self._own_address(name, pids)) is not None]
        return hits[0] if len(hits) == 1 else None

    def _own_address(self, name: str, pids: set[int]) -> _Person | None:
        """The one person of a conversation who writes from a personal address that is this person's: shown with
        their name; else a shorter form of it ("Ravi Kumar", "Kavya R") or no name, with an address that spells
        it. None when nobody, or more than one, fits."""
        people = [self.by_pid[p] for p in pids if p in self.by_pid and self.by_pid[p].kind == "freemail"]
        key, toks = name_key(name), set(name_tokens(name))
        own = [p for p in people if key in {name_key(n) for n in p.names if "@" not in n}]
        if not own:
            shown = {p.pid: [set(name_tokens(n)) for n in p.names if "@" not in n and name_tokens(n)] for p in people}
            own = [p for p in people if address_fits(p.email, name)
                   and (not shown[p.pid] or any(_short_form(t, toks) for t in shown[p.pid]))]
        return own[0] if len(own) == 1 else None

    def _resume_candidates(self, b: _Blob, own_side_phones: set[str]) -> list[_Cand]:
        """(a) the name at the top of a resume, with the emails and phones there; (c) a candidate who sent
        their own resume from a personal (freemail) address."""
        items = sorted((self.items[i] for i in b.items if i in self.items), key=lambda i: (i.date, i.id))
        if not items:
            return []
        text = self._att_text(b.blob)
        out: list[_Cand] = []
        name = _resume_name(text, b.filename)
        if name:
            head = "\n".join(_first_lines(text, 15))
            emails = {e for e in emails_in(head) if self._kind(e) not in ("owner", "internal", "role")}
            phones = {p for p in phones_in(head) if p not in own_side_phones}
            out.append(_Cand(name=name, how="resume", item_id=items[0].id, day=items[0].day, emails=emails,
                             phones=phones, blob=b.blob, skills=b.skill_hits))
        for it in items:
            sender = self.by_pid.get(it.sender) if it.sender is not None else None
            if sender is None or sender.kind != "freemail" or not sender.names:
                continue
            sname = cues.name_like(sender.names.most_common(1)[0][0])
            if sname:
                out.append(_Cand(name=sname, how="resume_sender", item_id=it.id, day=it.day, emails={sender.email},
                                 blob=b.blob, pid=sender.pid, skills=b.skill_hits))
        return out

    def _merge(self, records: list[_Cand]) -> None:
        """Sightings merge when they share an email or phone. Then sightings of the same name (2+ words,
        8+ letters) merge unless two of them both carry emails (or both phones) with none in common: see
        _same_name. Sightings of a shorter name merge only when they carry no email or phone."""
        uf = _UnionFind(len(records))
        first_with: dict[str, int] = {}
        for k, c in enumerate(records):
            for v in (*c.emails, *c.phones):
                if v in first_with:
                    uf.union(first_with[v], k)
                else:
                    first_with[v] = k
        comps: dict[int, list[int]] = defaultdict(list)
        for k in range(len(records)):
            comps[uf.find(k)].append(k)

        by_key: dict[str, list[list[int]]] = defaultdict(list)
        final: list[tuple[list[int], bool]] = []
        for members in comps.values():
            key = Counter(name_key(records[k].name) for k in members).most_common(1)[0][0]
            bare = not any(records[k].emails or records[k].phones for k in members)
            if len(key.split()) >= 2 and len(key) >= 8:
                by_key[key].append(members)
            elif bare:
                by_key["short:" + key].append(members)
            else:
                final.append((members, False))
        for groups in by_key.values():
            final.extend(self._same_name(records, groups))
        built = [self._candidate(records, members, ambiguous) for members, ambiguous in final]
        built.sort(key=lambda cb: (cb[1], cb[0]["name_key"], cb[0]["item_id"]))
        self.cands = [c for c, _day, _blobs in built]
        self.cand_blobs = [blobs for _c, _day, blobs in built]

    def _same_name(self, records: list[_Cand], groups: list[list[int]]) -> list[tuple[list[int], bool]]:
        """Groups of sightings that share a name. Groups carrying emails or phones gather into clusters that do
        not contradict each other (both with emails, or both with phones, and none in common). With one cluster
        everything is one candidate. With several, each cluster is its own candidate marked ambiguous, and a
        sighting with no email or phone joins the one cluster it shares a conversation with; if none or several,
        it is left out (the name search still links its email to every candidate of that name)."""
        clusters: list[tuple[list[int], set[str], set[str]]] = []
        bare: list[int] = []
        for members in sorted(groups, key=lambda m: min((records[k].day, records[k].item_id) for k in m)):
            emails = {e for k in members for e in records[k].emails}
            phones = {p for k in members for p in records[k].phones}
            if not emails and not phones:
                bare.extend(members)
                continue
            for cl_members, cl_emails, cl_phones in clusters:
                if not (emails and cl_emails and emails.isdisjoint(cl_emails)) and \
                        not (phones and cl_phones and phones.isdisjoint(cl_phones)):
                    cl_members.extend(members)
                    cl_emails |= emails
                    cl_phones |= phones
                    break
            else:
                clusters.append((list(members), emails, phones))
        if len(clusters) <= 1:
            return [((clusters[0][0] if clusters else []) + bare, False)]
        convs = [{self.items[records[k].item_id].conv for k in cl[0]} for cl in clusters]
        for k in bare:
            conv = self.items[records[k].item_id].conv
            hits = [n for n, cs in enumerate(convs) if conv in cs]
            if len(hits) == 1:
                clusters[hits[0]][0].append(k)
        return [(cl[0], True) for cl in clusters]

    def _candidate(self, records: list[_Cand], members: list[int], ambiguous: bool) -> tuple[dict, int, list[str]]:
        order = {"resume": 0, "submission_subject": 1, "resume_sender": 2}
        recs = sorted((records[k] for k in members), key=lambda c: (order[c.how], c.day, c.item_id))
        best = recs[0]
        emails = sorted({e for c in recs for e in c.emails})
        fams: Counter = Counter()
        for c in recs:
            fams.update(c.skills)
        pid = next((c.pid for c in recs if c.pid), None)
        if pid is None:
            pid = next((self.people[e].pid for e in emails if e in self.people), None)
        cand = {"name": best.name, "name_key": name_key(best.name), "emails": emails,
                "phones": sorted({p for c in recs for p in c.phones}), "how": best.how,
                "blob": next((c.blob for c in recs if c.blob), None), "item_id": best.item_id, "pid": pid,
                "skills": [f for f, _ in sorted(fams.items(), key=lambda kv: (-kv[1], kv[0]))],
                "ambiguous": ambiguous}
        resume_blobs = sorted({c.blob for c in recs if c.blob and c.how == "resume"})
        return cand, min(c.day for c in recs), resume_blobs

    # ------------------------------------------------------------------------------------------- mentions
    def _mentions(self) -> None:
        total = len(self.cands)
        self.progress("mentions", 0, total)
        found: set[tuple[int, int, str | None, str, str]] = set()     # (cid, item_id, blob, how, part)
        for cid, blobs in enumerate(self.cand_blobs, 1):
            for blob in blobs:
                found.update((cid, i, blob, "resume", "attachment") for i in self.blobs[blob].items if i in self.items)
        # emails and phones: one pass over what the emails and attachments contain, with a dict lookup
        lookup: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for cid, c in enumerate(self.cands, 1):
            for e in c["emails"]:
                lookup[e].append((cid, "email"))
            for p in c["phones"]:
                lookup[p].append((cid, "phone"))
        if lookup:
            for item_id, value, part in self.db.execute("SELECT item_id, value, part FROM temp.contacts"):
                for cid, how in lookup.get(value, ()):
                    found.add((cid, item_id, None, how, part))
            for blob, value in self.db.execute("SELECT blob, value FROM temp.blob_contacts"):
                for cid, how in lookup.get(value, ()):
                    found.update((cid, i, blob, how, "attachment") for i in self.blobs[blob].items if i in self.items)
        # names: full-text search for the words near each other, then an order-free check in Python
        texts = _TextCache(self)
        for cid, c in enumerate(self.cands, 1):
            for item_id, blob, part in self._name_mentions(c["name"], texts):
                found.add((cid, item_id, blob, "name", part))
            self.progress("mentions", cid, total)
        self.db.executemany("INSERT INTO candidate_mentions(cid, item_id, blob, how, part) VALUES(?,?,?,?,?)",
                            sorted(found, key=lambda f: (f[0], f[1], f[3], f[4], f[2] or "")))
        self.db.commit()
        self.stats["mentions"] = len(found)
        self.mentioned = {f[1] for f in found}

    def _name_mentions(self, name: str, texts: "_TextCache") -> list[tuple[int, str | None, str]]:
        words = _match_words(name)
        if len(words) < 2 or len(" ".join(words)) < 8:
            return []
        terms = [search._fts_term(w, phrase=True) for w in words]
        if any(t is None for t in terms):
            return []
        near = f"NEAR({' '.join(terms)}, 2)"
        out: list[tuple[int, str | None, str]] = []
        try:
            ids = [r[0] for r in self.db.execute("SELECT rowid FROM m.fts WHERE fts MATCH ?",
                                                 (f"{{subject body_text}} : {near}",))]
            blobs = [r[0] for r in self.db.execute(
                "SELECT blob FROM att_text WHERE rowid IN (SELECT rowid FROM fts_att WHERE fts_att MATCH ?)", (near,))]
        except sqlite3.OperationalError:
            return []
        for item_id in ids:
            if item_id in self.items:
                part = next((p for p in ("subject", "own", "quoted") if _near_window(texts.words(item_id, p), words)), None)
                if part:
                    out.append((item_id, None, part))
        for blob in blobs:
            b = self.blobs.get(blob)
            if b is not None and _near_window(texts.blob_words(blob), words):
                out.extend((i, blob, "attachment") for i in b.items if i in self.items)
        return out

    # --------------------------------------------------------------------------------------------- finish
    def _finish(self) -> None:
        """Mass-mail flags (the repeated-body rule needs the candidate mentions), then the meta rows."""
        repeats = Counter((it.sender, it.own_sha) for it in self.items.values() if it.own_sha)
        owner = self.people.get(self.owner_email)
        owner_pid = owner.pid if owner else None
        updates = []
        for it in self.items.values():
            repeated = bool(it.own_sha and repeats[(it.sender, it.own_sha)] >= 20 and it.id not in self.mentioned
                            and not it.att_count)
            reasons = _mass_reasons(it, owner_pid, repeated)
            if reasons:
                updates.append((",".join(reasons), it.id))
        self.db.executemany("UPDATE item_flags SET mass=1, mass_reasons=? WHERE item_id=?", updates)
        self.stats["mass"] = len(updates)
        self.stats["seconds"] = round(time.monotonic() - self.started, 1)
        meta = {"version": str(indexdb.VERSION),
                "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "owner_email": self.owner_email, "owner_domain": self.owner_domain,
                "owner_names": json.dumps(self.owner_names), "stats": json.dumps(self.stats)}
        self.db.executemany("INSERT INTO meta(key, value) VALUES(?,?)", list(meta.items()))
        self.db.commit()
        self.db.execute("ANALYZE main")     # not the attached, read-only mail.db
        self.db.commit()


# ---------------------------------------------------------------------------------------------- helpers

SAME_WORDS_CHARS = 60          # a PDF with fewer letters than this is not held to be another's copy


def ext_of(ext: str | None, filename: str | None) -> str:
    return (ext or "").lower().lstrip(".") or Path(filename or "").suffix.lower().lstrip(".")


def read_blob(pool: docworker.DocPool, b: _Blob, opts: PreindexOptions, ocr_seconds: float, blobs_dir: Path) -> doctext.DocResult:
    """The text of one attached file."""
    path = emlbuild.blob_path(blobs_dir, b.blob)
    return doctext.DocResult("failed", "", 0, False, "missing") if path is None else _Builder._read_again(pool, b, opts, ocr_seconds, path)


def read_tables(pool: docworker.DocPool, b: _Blob, opts: PreindexOptions, blobs_dir: Path) -> pdftables.Book:
    """The tables and fields of one PDF."""
    path = emlbuild.blob_path(blobs_dir, b.blob)
    return pdftables.Book("failed", "missing") if path is None else pool.tables(path, seconds=opts.doc_seconds)


def _words_hash(text: str | None) -> str:
    return hashlib.sha256(" ".join((text or "").split()).encode("utf-8", "replace")).hexdigest()


def _json_list(values: list[str]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def _ordered_map(fn: Callable, items: list, workers: int) -> Iterator:
    """fn over items on `workers` threads; results in input order, with only a few items in flight."""
    if not items:
        return
    ex = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pstv-preindex")
    pending: list[Future] = []
    source = iter(items)
    try:
        for x in source:
            pending.append(ex.submit(fn, x))
            if len(pending) >= workers * 3:
                break
        while pending:
            result = pending.pop(0).result()
            nxt = next(source, None)
            if nxt is not None:
                pending.append(ex.submit(fn, nxt))
            yield result
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


def _drop_shared_contacts(records: list[_Cand]) -> None:
    """An email or phone at the top of resumes of different people (a vendor's contact line) is nobody's own."""
    owners: dict[str, set[str]] = defaultdict(set)
    for c in records:
        if c.how == "resume":
            for v in (*c.emails, *c.phones):
                owners[v].add(name_key(c.name))
    shared = {v for v, keys in owners.items() if len(keys) > 1}
    if shared:
        for c in records:
            c.emails -= shared
            c.phones -= shared


def _without_signature(own: str, sig: list[str]) -> str:
    """The own text without its last len(sig) non-empty lines."""
    if not sig:
        return own
    lines = own.rstrip().split("\n")
    need, k = len(sig), len(lines)
    while k > 0 and need > 0:
        k -= 1
        if lines[k].strip():
            need -= 1
    return "\n".join(lines[:k])


def _first_lines(text: str, n: int) -> list[str]:
    """The first n non-empty lines, skipping "[Sheet: ...]" and "[Slide n]" markers."""
    out: list[str] = []
    for line in (text or "").split("\n"):
        s = line.strip()
        if s and not _MARKER_LINE.match(s):
            out.append(s)
            if len(out) == n:
                break
    return out


def _resume_like_body(own: str) -> bool:
    """An email body that is itself a resume (pasted in): long, with three or more section headings."""
    if len(own) < 1000:
        return False
    heads = {w for line in own.lower().split("\n") for w in _SECTION_WORDS if line.strip().startswith(w)}
    return len(heads) >= 3


def _resume_signals(filename: str, ext: str, result: doctext.DocResult) -> int:
    """How many of the 5 resume signals an attachment shows: a resume/CV file name; section words; an email
    or phone in the first 15 lines; 3 or more skill families; fewer than 6 pages."""
    text = result.text or ""
    n = 1 if _RESUME_FILE.search(filename or "") else 0
    low = text[:20000].lower()
    if sum(1 for w in _SECTION_WORDS if re.search(rf"\b{w}\b", low)) >= 2:
        n += 1
    head = "\n".join(_first_lines(text, 15))
    if emails_in(head) or phones_in(head):
        n += 1
    if len(skills.scan(text[:50000])) >= 3:
        n += 1
    if ext == "pdf":
        n += 1 if 0 < result.pages_read < 6 and result.status != "truncated" else 0
    elif len(text) < 18000:
        n += 1
    return n


_TRACKER_SCAN = 10        # lines of each sheet looked at for a tracker's header row


def _is_tracker(text: str) -> bool:
    """A spreadsheet with a row of 2 or more tracker headings (name, client, rate, start ...) among the first
    lines of any of its sheets: a title row above the header, or a summary first sheet, no longer hides one."""
    for lines in _sheet_heads(text, _TRACKER_SCAN):
        for line in lines:
            cells = re.split(r"\s\|\s|\t|,|;", line.lower())
            if len({w for c in cells for w in _WORDS.findall(c) if w in _TRACKER_WORDS}) >= 2:
                return True
    return False


def _sheet_heads(text: str, n: int) -> list[list[str]]:
    """The first n non-empty lines of each sheet of a spreadsheet's text (a sheet starts at doctext's
    "[Sheet: name]" line; csv text is one sheet)."""
    out: list[list[str]] = [[]]
    for line in (text or "").split("\n"):
        s = line.strip()
        if not s:
            continue
        if _MARKER_LINE.match(s):
            if out[-1]:
                out.append([])
            continue
        if len(out[-1]) < n:
            out[-1].append(s)
    return [lines for lines in out if lines]


def _resume_name(text: str, filename: str) -> str | None:
    """The candidate's name from the first 8 lines of a resume: each line that passes the name filter
    scores 2 when its words are in the file name and 1 when it is the first line; the best wins. With no
    such line, the name comes from the file name."""
    best: tuple[int, str] | None = None
    for i, line in enumerate(_first_lines(text, 8)):
        line = title_case_caps(line)
        first_segment = _LINE_SEGMENTS.split(line)[0]
        name = cues.name_like(line) or (cues.name_like(first_segment) if first_segment != line else None)
        if name:
            score = cues.filename_bonus(name, filename) + (1 if i == 0 else 0)
            if best is None or score > best[0]:
                best = (score, name)
    if best is not None:
        return best[1]
    return cues.name_like("", filename=filename) if filename else None


def _subject_name(subject: str) -> str | None:
    """A candidate's name from "Submission - Ravi Kumar - Java" (or Profile/Resume/Candidate ...), from
    "<Name> - <Skill> - <Client>" or from "<Topic>_ <Name>". "Java Developer - Northwind - Remote" gives nothing."""
    s = strip_subject_prefixes(subject)
    if not s:
        return None
    m = _SUBJECT_KEYWORD.search(s)
    if m:
        for seg in _SUBJECT_SPLIT.split(m.group(1)):
            seg = (seg or "").strip()
            for option in (seg, *seg.split(",")):
                name = cues.name_like(option.strip())
                if name:
                    return name
    parts = [p.strip() for p in _DASH_SPLIT.split(s)]
    if len(parts) >= 2 and skills.scan(parts[1]):
        return cues.name_like(parts[0])
    if "_" in s:
        # "Service Agreement_ Ravi Kumar", "Welcome aboard_ Ravi Kumar !!!", "AGREEMENT _Ravi Kumar__Northwind":
        # a name set off by underscores after the topic
        names = {n for n in (cues.name_like(seg.strip(_SEGMENT_TAIL)) for seg in _UNDERSCORES.split(s)[1:]) if n}
        if len(names) == 1:
            return names.pop()
    return None


def _short_form(shown: set[str], toks: set[str]) -> bool:
    """A shown name that is a shorter form of the full one: every word is one of its words, or the initial of one
    ("Kavya R" of Kavya Raghunathan), and at least one whole word is."""
    whole = shown & toks
    return bool(whole) and all(t in toks or (len(t) == 1 and any(x.startswith(t) for x in toks)) for t in shown)


def _match_words(name: str) -> list[str]:
    """The words of a name as the full-text index splits them, initials dropped."""
    return [w for w in _WORDS.findall(norm(" ".join(name_tokens(name)))) if len(w) >= 2]


def _near_window(tokens: list[str], words: list[str], span: int = 3) -> bool:
    """True when every word appears within span+1 consecutive tokens, in any order
    ("Nikhil Varmaan" and "Varmaan, Nikhil" both pass)."""
    want = set(words)
    positions = [(k, w) for k, w in enumerate(tokens) if w in want]
    if len({w for _, w in positions}) < len(want):
        return False
    counts: Counter = Counter()
    lo = 0
    for pos, word in positions:
        counts[word] += 1
        while pos - positions[lo][0] > span:
            gone = positions[lo][1]
            counts[gone] -= 1
            if not counts[gone]:
                del counts[gone]
            lo += 1
        if len(counts) == len(want):
            return True
    return False


def _mass_reasons(it: _Item, owner_pid: int | None, repeated: bool) -> list[str]:
    """Why an email counts as mass mail (section 4.1.8); [] when it does not."""
    others = [p for p in it.to_cc if p != owner_pid]
    bcc_only = it.has_bcc and not others
    if (not bcc_only and owner_pid is not None and it.sender != owner_pid and others
            and owner_pid not in it.to_cc):
        bcc_only = True      # the owner got it without being in To or Cc
    reasons: list[str] = []
    if it.n_recipients >= 15:
        reasons.append("recipients")
    if it.doc_type == "hotlist":
        reasons.append("hotlist")
    if it.doc_type == "requirement" and (it.n_recipients >= 8 or bcc_only):
        reasons.append("blast")
    if it.n_skills_own >= 8 and not it.resume_like:
        reasons.append("many_skills")
    if it.newsletter:
        reasons.append("newsletter")
    if repeated:
        reasons.append("repeated_body")
    if not reasons:
        return []        # bcc_only counts only together with another reason
    if it.doc_type in cues.PLACEMENT_TYPES and it.n_recipients < 15:
        return []        # a placement email to a few people is never mass mail
    if bcc_only:
        reasons.append("bcc_only")
    return reasons


class _TextCache:
    """Tokenised subject, own text and quoted text of emails, and attachment text, for the name check."""

    def __init__(self, builder: _Builder, size: int = 2000):
        self.b = builder
        self.size = size
        self.items: dict[int, dict[str, list[str]]] = {}
        self.blobs: dict[str, list[str]] = {}

    def words(self, item_id: int, part: str) -> list[str]:
        cached = self.items.get(item_id)
        if cached is None:
            row = self.b.db.execute("SELECT subject, body_text, body_full FROM m.items WHERE id=?", (item_id,)).fetchone()
            own, quoted = split_quoted(emlbuild.full_text(row)[:self.b.opts.body_chars]) if row else ("", "")
            cached = {"subject": _WORDS.findall(norm(row["subject"] or "")) if row else [],
                      "own": _WORDS.findall(norm(own)), "quoted": _WORDS.findall(norm(quoted))}
            if len(self.items) >= self.size:
                self.items.pop(next(iter(self.items)))
            self.items[item_id] = cached
        return cached[part]

    def blob_words(self, blob: str) -> list[str]:
        cached = self.blobs.get(blob)
        if cached is None:
            cached = _WORDS.findall(norm(self.b._att_text(blob)))
            if len(self.blobs) >= 200:
                self.blobs.pop(next(iter(self.blobs)))
            self.blobs[blob] = cached
        return cached


__all__ = ["PreindexOptions", "STAGES", "build"]
