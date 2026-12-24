"""Units: what the AI reads for one conversation (or one part of a long one), as numbered blocks.

A unit holds a whole conversation in date order. Each email gets E<n>.B0 (a header line) and then its own
text in blocks of at most 600 characters, its signature as one block, HTML table rows one per block, and
quoted text only when it is not a copy of an earlier email in the conversation. Attachments get A<n>.B0 and
then a resume (whole or an excerpt), tracker rows, or windows around the matching words. Every block's text
is masked (mask.Masker) and stored exactly as it is sent. E and A numbers are global within one ask.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import cues, doctext, htmlsafe, skills
from .askstore import Block, ItemMeta, Plan, Ranked, Unit
from .emlbuild import full_text
from .funnel import event_targets
from .llm import block_tokens
from .mask import Masker
from .textutil import (clean_text, emails_in, loose, name_tokens, pack_lines, phones_in, signature_lines,
                       split_quoted, strip_boilerplate, strip_subject_prefixes)

BLOCK_CHARS = 600
ROW_CHARS = 1500            # one spreadsheet or table row stays one block: its name, email and phone together
CELL_CHARS = 120            # a row longer than that has its long cells (notes, comments) shortened first
SUBJECT_PART = " | Subject: "          # the header's last part (verify._SUBJECT finds it there)
MAX_MESSAGES = 25            # emails read per conversation; the least relevant are left out first
MAX_PARTS = 8                # unit parts per conversation (a backstop for very long threads)
MAX_RECIPIENTS = 6
QUOTE_PROBE = 300            # loose characters compared by the same-conversation quote rule
EARLIER_SCAN_CHARS = 200_000  # earlier own text searched for a quote's probe, newest email first
QUOTE_CAP = 1500             # quoted text kept per email when it is not a copy of an earlier one
EXCERPT_TOKENS = 150
CONTACT_LINES = 15
SKILL_LINES = 5
WINDOW_CHARS = 400
MAX_WINDOWS = 5
MAX_TRACKER_ROWS = 1000      # matching rows of one tracker sent (long ones are split over units); the rest are counted
TRACKER_CHARS = 120_000      # and at most this much of its rows' text (a roster of a few hundred consultants)
DEEP_ATT_CHARS = 60_000      # In depth: an attachment's text sent whole, up to this much (about 15,000 tokens)
UNREADABLE = ("too_large", "scanned", "locked", "aes_unreadable", "failed",   # files that could not be read
              "image", "unsupported", "too_slow")
SCAN_CHARS = 60_000          # attachment text scanned for words and cues
HTML_LIMIT = 500_000
ROW_MARK = ""          # marks a table-row line while an HTML body is converted (private-use character)
SAME_FILE = "(same file as A{m})"
_ID_PLACEHOLDER = "E000.B00"
_HEADER_LABEL = re.compile(r"^\s*(?:>\s*)*(?:from|sent|date|to|cc|bcc|subject|importance)\s*:", re.I)
_QUOTE_MARKER = re.compile(r"^\s*(?:>\s*)*(?:-{2,}\s*(?:original message|forwarded message)\s*-{2,}|_{10,}|"
                           r"begin forwarded message:|on\s.{4,200}\swrote:)\s*$", re.I)


# --------------------------------------------------------------------------------------------- HTML tables

_HEADER_CELL = re.compile(r"^[^\d@]{1,40}$")


class _TableText(htmlsafe.QuickParser):
    """HTML -> text where every table row with two or more filled cells is one line starting with ROW_MARK
    (cells joined by " | "). Rows of layout tables (one cell, or holding another table) stay plain text.

    When a table's first row reads as column headings (short cells, no digits), each later row with the same
    number of cells carries them, like a tracker row: "Consultant: Lucas Ferrante | Start date: 05/06/2024".
    A row then holds the words that say what its values are, so a value is checked against its own row and
    never against a heading shared with another person's row.

    A link's address is written after its words, in its row or text ("Timesheet: Download the file (https://…)"),
    as htmlsafe.LinkNotes writes it: the AI then knows where a button points."""

    _BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "hr", "ul", "ol"}
    _SKIP = {"script", "style", "head", "title", "noscript", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.rows: list[dict] = []          # open rows: {"cells": [...], "cur": list|None, "nested": bool, "depth": n}
        self.depth = 0                      # table nesting depth
        self.tables: list[dict] = []        # open tables: {"header": [...] | None, "rows": n}
        self.n_rows = 0
        self.links = htmlsafe.LinkNotes()

    def _sink(self) -> list[str]:
        if self.rows and self.rows[-1]["cur"] is not None:
            return self.rows[-1]["cur"]
        return self.out

    def _close_cell(self, row: dict) -> None:
        if row["cur"] is not None:
            row["cells"].append(re.sub(r"\s+", " ", " ".join(row["cur"])).strip())
            row["cur"] = None

    def _close_row(self) -> None:
        row = self.rows.pop()
        self._close_cell(row)
        raw = row["cells"]
        cells = [c for c in raw if c]
        table = self.tables[row["depth"] - 1] if 0 < row["depth"] <= len(self.tables) else None
        if not row["nested"] and len(cells) >= 2:
            if table is not None and table["rows"] == 0 and len(cells) == len(raw) \
                    and all(_HEADER_CELL.match(c) for c in cells):
                table["header"] = raw          # written out at the end only if no row used it
            elif table is not None and table["header"] and len(raw) == len(table["header"]):
                pairs = [f"{h}: {v}" if h else v for h, v in zip(table["header"], raw, strict=True) if v]
                self.out.append("\n" + ROW_MARK + " | ".join(pairs) + "\n")
                table["used"] = True
                self.n_rows += 1
            else:
                self._flush_header(table)
                self.out.append("\n" + ROW_MARK + " | ".join(cells) + "\n")
                self.n_rows += 1
            if table is not None:
                table["rows"] += 1
        elif cells:
            self._flush_header(table)
            self.out.append("\n" + "\n".join(cells) + "\n")

    def _flush_header(self, table: dict | None) -> None:
        """A heading row that no later row used is written as an ordinary row, in its place."""
        if table and table["header"] and not table.get("used"):
            self.out.append("\n" + ROW_MARK + " | ".join(c for c in table["header"] if c) + "\n")
            self.n_rows += 1
        if table:
            table["header"] = None

    def _close_table(self) -> None:
        self._flush_header(self.tables.pop() if self.tables else None)

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip += 1
        elif tag == "a":
            if not self.skip:
                self.links.start(attrs, self._sink())
        elif tag == "img":
            if not self.skip:
                self.links.picture(attrs)
        elif tag == "table":
            if self.tables:
                self._flush_header(self.tables[-1])
            if self.rows and self.rows[-1]["cur"] is not None:
                # a table inside a cell: the outer row is layout; what its cell held so far is plain text
                outer = self.rows[-1]
                outer["nested"] = True
                self._close_cell(outer)
            self.depth += 1
            self.tables.append({"header": None, "rows": 0})
            self.out.append("\n")
        elif tag == "tr":
            while self.rows and self.rows[-1]["depth"] >= self.depth:
                self._close_row()        # a row left open by the previous <tr>
            self.rows.append({"cells": [], "cur": None, "nested": False, "depth": self.depth})
        elif tag in ("td", "th"):
            if self.rows:
                self._close_cell(self.rows[-1])
                self.rows[-1]["cur"] = []
            else:
                self.out.append(" ")
        elif tag in self._BLOCK:
            self._sink().append(" " if self._sink() is not self.out else "\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skip:
            self.skip -= 1
        elif tag == "a":
            self.links.end(self._sink())
        elif tag in ("td", "th"):
            if self.rows:
                self._close_cell(self.rows[-1])
        elif tag == "tr":
            if self.rows and self.rows[-1]["depth"] == self.depth:
                self._close_row()
        elif tag == "table":
            while self.rows and self.rows[-1]["depth"] >= self.depth:
                self._close_row()
            if self.depth:
                self._close_table()
            self.depth = max(0, self.depth - 1)
            self.out.append("\n")
        elif tag in self._BLOCK:
            self._sink().append(" " if self._sink() is not self.out else "\n")

    def handle_data(self, data):
        if not self.skip:
            self._sink().append(data)

    def result(self) -> str:
        self.links.end(self._sink())
        while self.rows:
            self._close_row()
        while self.tables:
            self._close_table()
        text = "".join(self.out)
        text = "\n".join(re.sub(r"[ \t\r\f\v ]+", " ", line).strip() for line in text.split("\n"))
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def html_table_text(html: str) -> str | None:
    """The HTML body as text with table rows marked, or None when it has no data table (then the plain
    text body is used)."""
    if not html or "<tr" not in html.lower():
        return None
    p = _TableText()
    try:
        p.feed(html[:HTML_LIMIT])
        text = p.result()
    except Exception:          # malformed HTML: fall back to the plain text body
        return None
    return text if p.n_rows else None


# --------------------------------------------------------------------------------------------- pieces

@dataclass(slots=True)
class _Piece:
    kind: str
    text: str


@dataclass(slots=True)
class _AttInfo:
    blob: str
    filename: str
    status: str
    is_resume: bool
    is_tracker: bool
    text: str
    reason: str                       # resume|tracker|match|cue
    cand: dict | None = None          # the resume's candidate


@dataclass(slots=True)
class _Msg:
    item_id: int
    date: str
    mass: bool
    header: str
    pieces: list[_Piece]
    atts: list[_AttInfo]
    hit: bool
    own_loose: str
    mention_keys: set[str] = field(default_factory=set)    # name keys of candidates named in its own text
    cids: set[int] = field(default_factory=set)
    unreadable: list[str] = field(default_factory=list)    # blobs of its attachments that could not be read


def _segments(text: str) -> list[_Piece]:
    """Own text -> text blocks (packed, ≤ 600 chars) and table_row blocks; packing never crosses a row."""
    out: list[_Piece] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            out.extend(_Piece("text", chunk) for chunk in pack_lines("\n".join(buf), BLOCK_CHARS))
            buf.clear()

    for line in text.split("\n"):
        if line.startswith(ROW_MARK):
            flush()
            row = line[len(ROW_MARK):].strip()
            if row:
                out.append(_Piece("table_row", fit_row(row)))
        else:
            buf.append(line)
    flush()
    return out


def clip(text: str, n: int) -> str:
    """text cut to at most n characters, before a web address rather than inside it (a cut address is worse
    than none)."""
    return text[:htmlsafe.cut_clear(text, n)]


def fit_row(row: str, limit: int = ROW_CHARS) -> str:
    """A table or tracker row as one block. A row longer than `limit` has its long cells (notes, comments)
    shortened first, so the short ones at its far end (an email, a phone) are kept; one still too long is cut."""
    if len(row) <= limit:
        return row
    cells = [c if len(c) <= CELL_CHARS else clip(c, CELL_CHARS - 1).rstrip() + "…" for c in row.split(" | ")]
    return clip(" | ".join(cells), limit)


def _without_signature(own: str, sig: list[str]) -> str:
    """Own text minus its trailing signature lines (signature_lines returns them stripped, in order)."""
    if not sig:
        return own
    lines = own.rstrip().split("\n")
    want = list(sig)
    while lines and want:
        if not lines[-1].strip():
            lines.pop()
            continue
        if lines[-1].strip() == want[-1]:
            lines.pop()
            want.pop()
        else:
            return own          # not a clean tail: keep the text whole rather than lose words
    return "\n".join(lines).rstrip()


def _quote_probe(quoted: str) -> str:
    """The first QUOTE_PROBE loose characters of quoted text, after its marker and header lines."""
    lines = quoted.replace(ROW_MARK, "").split("\n")
    i = 0
    while i < len(lines) and (not lines[i].strip() or _QUOTE_MARKER.match(lines[i]) or _HEADER_LABEL.match(lines[i])):
        i += 1
    return loose("\n".join(lines[i:]))[:QUOTE_PROBE]


class _EarlierOwn:
    """The own text of the emails already read in a conversation. A quote nearly always copies a recent email,
    so the search runs newest first and stops after EARLIER_SCAN_CHARS: an unbounded search of all earlier text
    for every email makes long threads quadratic. A copy found nowhere is kept (capped at QUOTE_CAP)."""

    def __init__(self) -> None:
        self.chunks: list[str] = []

    def add(self, own_loose: str) -> None:
        if own_loose:
            self.chunks.append(own_loose)

    def has(self, probe: str) -> bool:
        scanned = 0
        for chunk in reversed(self.chunks):
            if probe in chunk:
                return True
            scanned += len(chunk)
            if scanned >= EARLIER_SCAN_CHARS:
                break
        return False


# --------------------------------------------------------------------------------------------- the builder

MAX_NAME_CHARS = 200        # a display name as the AI and the checks read it (a crafted one can be any length)


def _person(name: str, addr: str) -> str:
    name = " ".join((name or "").split())[:MAX_NAME_CHARS]
    addr = (addr or "").strip()[:MAX_NAME_CHARS]
    if name and addr and name.lower() != addr.lower():
        return f"{name} <{addr}>"
    return name or addr


def _people_list(people: list[str], limit: int = MAX_RECIPIENTS) -> str:
    shown = ", ".join(people[:limit])
    return shown + (f", +{len(people) - limit}" if len(people) > limit else "")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def tracker_key(row_text: str) -> str:
    """The `sent` key of a tracker row (the same row in next week's tracker has the same key)."""
    return "row:" + _sha(loose(row_text))[:24]


def sent_keys_from_blocks(blocks: list[Block]) -> set[str]:
    """Rebuilds the `sent` set from stored blocks: blobs of resumes sent whole (their att_header says
    "(resume)") and the keys of tracker rows already sent."""
    out: set[str] = set()
    for b in blocks:
        if b.kind == "att_header" and b.blob and "(resume)" in b.text:
            out.add(b.blob)
        elif b.kind == "tracker_row":
            out.add(tracker_key(b.text))
    return out


class _Builder:
    def __init__(self, conn: sqlite3.Connection, plan: Plan, masker: Masker, *, unit_tokens: int,
                 resume_tokens: int, cpt: float, sent: set[str], deep: bool = False):
        self.conn = conn
        self.plan = plan
        # In depth: everything is sent (bulk mail, every email of a long thread, every readable attachment whole,
        # every tracker row); only what is sent twice is left out (quoted copies, repeated signatures and files).
        self.deep = deep
        self.masker = masker
        self.unit_tokens = max(200, int(unit_tokens))
        self.resume_chars = int(resume_tokens * cpt)
        self.excerpt_chars = int(EXCERPT_TOKENS * cpt)
        self.cpt = cpt
        self.sent = sent
        self.evs, self.docs = event_targets(plan.events)
        self.words = [w for w in (*plan.skill_words, *plan.extra_terms, *([plan.company] if plan.company else []))
                      if loose(w)]
        self.families = set(skills.expand(plan.skills))
        # Nothing in the question narrows a tracker's rows ("every candidate submitted or placed"): all of them
        # are sent (up to MAX_TRACKER_ROWS a sheet), each row a candidate the answer may need.
        self.all_rows = deep or not (self.families or self.words or plan.person)
        self._att_cache: dict[str, tuple] = {}
        self._cands_by_blob: dict[str, dict | None] = {}

    # ------------------------------------------------------------------ text checks
    def mask(self, text: str) -> str:
        return self.masker.mask(clean_text(text))

    def tokens(self, kind: str, text: str, block_id: str = _ID_PLACEHOLDER) -> int:
        doc = json.dumps({"id": block_id, "kind": kind, "text": text}, ensure_ascii=False, separators=(",", ":"))
        # the block's own characters only: estimate_tokens adds 8 for a request's own framing, which counted once
        # per block over a whole ask was 0.62M phantom tokens on a real mailbox (audit, 2026-12-21)
        return block_tokens(doc, self.cpt)

    def has_terms(self, text: str) -> bool:
        """The text holds one of the plan's skills or words (what S1 searched for)."""
        if self.families and self.families & set(skills.scan(text)):
            return True
        lt = loose(text)
        return any(loose(w) in lt for w in self.words)

    def has_cue(self, text: str) -> bool:
        return bool(cues.cues_in(text) & self.evs)

    # ------------------------------------------------------------------ conversation
    def conversation(self, ranked: Ranked) -> tuple[list[_Msg], int]:
        flags = self.conn.execute(
            """SELECT i.id, f.mass FROM ix.item_flags f JOIN items i ON i.id = f.item_id
               WHERE f.conv = ? ORDER BY i.date, i.id""", (ranked.conv,)).fetchall()
        if not flags:
            return [], 0
        if not self.deep and any(not mass for _, mass in flags):
            flags = [(item_id, mass) for item_id, mass in flags if not mass]
        ids = [item_id for item_id, _ in flags]
        recips = self._recipients(ids)
        mentions = self._mentions(ids)
        hit_ids = set(ranked.item_ids)
        linked = set(ranked.cids)
        msgs: list[_Msg] = []
        earlier_own = _EarlierOwn()
        for r in self._bodies(ids):      # one email's body in memory at a time, not the whole thread's
            m = self.message(r, recips.get(r["id"], {}), earlier_own)
            item_cues = {c for c in (r["cues"] or "").split(",") if c}
            own_mentions = mentions.get(r["id"], [])
            m.mention_keys = {key for cid, part, key in own_mentions if part == "own" and key}
            m.cids = {cid for cid, part, key in own_mentions if part != "quoted"}
            m.hit = r["id"] in hit_ids or bool(item_cues & self.evs) or bool(m.cids & linked)
            earlier_own.add(m.own_loose)
            msgs.append(m)
        return self.select(msgs)

    def _bodies(self, ids: list[int]):
        """The rows of these emails, in the given (date) order, fetched a few at a time."""
        for start in range(0, len(ids), 50):
            part = ids[start:start + 50]
            rows = self.conn.execute(
                """SELECT i.id, i.date, i.subject, i.sender_name, i.sender_email, i.body_text, i.body_full,
                          i.body_kind, i.raw_html, i.body_html, f.mass, f.cues
                   FROM ix.item_flags f JOIN items i ON i.id = f.item_id
                   WHERE i.id IN (SELECT value FROM json_each(?))""", (json.dumps(part),)).fetchall()
            by_id = {r["id"]: r for r in rows}
            yield from (by_id[i] for i in part if i in by_id)

    def select(self, msgs: list[_Msg]) -> tuple[list[_Msg], int]:
        """Keeps at most MAX_MESSAGES emails and MAX_PARTS parts' worth of tokens: emails with a hit first,
        then those nearest to a hit. Returns (kept emails in date order, number left out)."""
        if self.deep:
            return msgs, 0
        budget = MAX_PARTS * self.unit_tokens
        sizes = [self.msg_tokens(m, set()) for m in msgs]
        if len(msgs) <= MAX_MESSAGES and sum(sizes) <= budget:
            return msgs, 0
        hits = [i for i, m in enumerate(msgs) if m.hit] or [len(msgs) - 1]
        order = sorted(range(len(msgs)), key=lambda i: (not msgs[i].hit, min(abs(i - h) for h in hits), -i))
        keep: set[int] = set()
        used = 0
        for i in order:
            if len(keep) >= MAX_MESSAGES:
                break
            if used + sizes[i] > budget and keep:
                continue
            keep.add(i)
            used += sizes[i]
        return [m for i, m in enumerate(msgs) if i in keep], len(msgs) - len(keep)

    def _recipients(self, ids: list[int]) -> dict[int, dict[str, list[str]]]:
        out: dict[int, dict[str, list[str]]] = {}
        rows = self.conn.execute(
            """SELECT item_id, kind, name, email FROM recipients WHERE item_id IN (SELECT value FROM json_each(?))
               ORDER BY rowid""", (json.dumps(ids),))
        for item_id, kind, name, email in rows:
            out.setdefault(item_id, {}).setdefault(kind, []).append(_person(name, email))
        return out

    def _mentions(self, ids: list[int]) -> dict[int, list[tuple[int, str, str]]]:
        out: dict[int, list[tuple[int, str, str]]] = {}
        rows = self.conn.execute(
            """SELECT m.item_id, m.cid, m.part, c.name_key FROM ix.candidate_mentions m
               JOIN ix.candidates c ON c.cid = m.cid WHERE m.item_id IN (SELECT value FROM json_each(?))""",
            (json.dumps(ids),))
        for item_id, cid, part, key in rows:
            out.setdefault(item_id, []).append((cid, part or "", key or f"cid:{cid}"))
        return out

    # ------------------------------------------------------------------ one email
    def message(self, r, recips: dict[str, list[str]], earlier_own: _EarlierOwn) -> _Msg:
        when = (r["date"] or "")[:16].replace("T", " ")
        to = recips.get("to", [])
        parts = [when or "(no date)", f"From: {_person(r['sender_name'], r['sender_email']) or '(unknown)'}",
                 f"To: {_people_list(to) if to else '(none)'}"]
        if recips.get("cc"):
            parts.append(f"Cc: {_people_list(recips['cc'])}")
        header = " | ".join(parts) + SUBJECT_PART + (r['subject'] or '').strip()[:300]

        body = self._body(r)
        own_raw, quoted = split_quoted(body)
        own = strip_boilerplate(own_raw)
        sig = signature_lines(own)
        if any(ROW_MARK in s for s in sig):
            sig = []
        pieces = _segments(_without_signature(own, sig))
        if sig:
            pieces.append(_Piece("signature", "\n".join(sig)))
        if quoted:
            probe = _quote_probe(quoted)
            if probe and not earlier_own.has(probe):
                kept = clip(quoted.replace(ROW_MARK, ""), QUOTE_CAP).strip()
                pieces.extend(_Piece("quote", chunk) for chunk in pack_lines(kept, BLOCK_CHARS))
        unreadable: list[str] = []
        return _Msg(item_id=r["id"], date=r["date"] or "", mass=bool(r["mass"]), header=header, pieces=pieces,
                    atts=self.attachments(r["id"], own, unreadable), hit=False, own_loose=loose(own_raw),
                    unreadable=unreadable)

    def _body(self, r) -> str:
        return email_body(r)

    # ------------------------------------------------------------------ attachments
    def _att_row(self, blob: str) -> tuple | None:
        if blob not in self._att_cache:
            self._att_cache[blob] = self.conn.execute(
                "SELECT status, is_resume, is_tracker, text FROM ix.att_text WHERE blob = ?", (blob,)).fetchone()
        return self._att_cache[blob]

    def _resume_candidate(self, blob: str) -> dict | None:
        if blob not in self._cands_by_blob:
            r = self.conn.execute("SELECT name, name_key, emails, phones FROM ix.candidates WHERE blob = ? "
                                  "ORDER BY cid LIMIT 1", (blob,)).fetchone()
            self._cands_by_blob[blob] = None if r is None else {
                "name": r[0] or "", "name_key": r[1] or "", "emails": _list(r[2]), "phones": _list(r[3])}
        return self._cands_by_blob[blob]

    def attachments(self, item_id: int, own: str, unreadable: list[str] | None = None) -> list[_AttInfo]:
        """The attachments of this email worth reading. unreadable: gets the blobs of those that could not be
        read (too large, scanned, locked, damaged, a picture with no OCR, a kind no reader opens, too slow), which
        the ask counts and tells."""
        out: list[_AttInfo] = []
        rows = self.conn.execute(
            """SELECT filename, blob FROM attachments WHERE item_id = ? AND inline = 0 AND blob IS NOT NULL
               AND embedded_item_id IS NULL ORDER BY position""", (item_id,)).fetchall()
        for filename, blob in rows:
            row = self._att_row(blob)
            if row is not None and row[0] in UNREADABLE and unreadable is not None and blob not in unreadable:
                unreadable.append(blob)
            if row is None or row[0] not in ("ok", "truncated") or not (row[3] or "").strip():
                continue
            status, is_resume, is_tracker, text = row
            head = text[:SCAN_CHARS]
            cand = self._resume_candidate(blob) if is_resume else None
            if is_resume and cand:
                reason = "resume"
            elif is_tracker:
                reason = "tracker"
            elif self.has_terms(head):
                reason = "match"
            elif self.has_cue(head):
                reason = "cue"
            elif self.deep:
                reason = "whole"
            else:
                continue
            out.append(_AttInfo(blob=blob, filename=filename or "attachment", status=status,
                                is_resume=bool(is_resume), is_tracker=bool(is_tracker), text=text, reason=reason,
                                cand=cand))
        return out

    def att_content(self, att: _AttInfo, sent: set[str], unit_cands: list[dict],
                    left: dict | None = None) -> tuple[str, list[_Piece], list[str]]:
        """(status note, pieces, new `sent` keys) for one attachment, given what this ask has already sent.
        left: gets the number of its matching tracker rows not sent ("tracker_rows")."""
        truncated = " (first pages only)" if att.status == "truncated" else ""
        if att.reason == "resume":
            full_ok = (self.deep or self.plan.skill_meaning in ("resume", "any")) and att.blob not in sent
            if full_ok:
                text = att.text[:self.resume_chars]
                return "(resume)" + truncated, [_Piece("text", c) for c in pack_lines(text, BLOCK_CHARS)], [att.blob]
            return "(resume excerpt)" + truncated, [_Piece("text", c) for c in self.excerpt(att)], []
        if att.reason == "tracker":
            rows, keys, over = self.tracker_rows(att, sent, unit_cands)
            if left is not None and over:
                left["tracker_rows"] = int(left.get("tracker_rows") or 0) + over
            which = "its rows" if self.all_rows else "rows that match"
            note = f"(tracker: {which})" if not over else f"(tracker: {which}; {over} more rows not included)"
            return note, [_Piece("tracker_row", r) for r in rows], keys
        if self.deep:
            text = att.text[:DEEP_ATT_CHARS]
            cut = " (first pages only)" if att.status == "truncated" or len(att.text) > DEEP_ATT_CHARS else ""
            return "(whole file)" + cut, [_Piece("text", c) for c in pack_lines(text, BLOCK_CHARS)], []
        return "(parts that match)" + truncated, [_Piece("text", w) for w in self.windows(att.text)], []

    def excerpt(self, att: _AttInfo) -> list[str]:
        """About 150 tokens of a resume: contact lines from the top, then lines naming the plan's skills."""
        lines = [ln.strip() for ln in att.text.split("\n") if ln.strip()]
        name = set(name_tokens(att.cand["name"])) if att.cand else set()
        picked: list[str] = []
        for ln in lines[:CONTACT_LINES]:
            low = set(name_tokens(ln))
            if emails_in(ln) or phones_in(ln) or (name and name <= low):
                picked.append(ln[:200])
        n_skill = 0
        for ln in lines:
            if n_skill >= SKILL_LINES:
                break
            if ln[:200] not in picked and self.has_terms(ln):
                picked.append(ln[:200])
                n_skill += 1
        out, used = [], 0
        for ln in picked:
            if used + len(ln) > self.excerpt_chars and out:
                break
            out.append(ln)
            used += len(ln) + 1
        return pack_lines("\n".join(out), BLOCK_CHARS)

    def windows(self, text: str) -> list[str]:
        """Up to 5 windows of about 400 characters around lines naming the plan's words or events."""
        lines = text.split("\n")
        starts, pos = [], 0
        for ln in lines:
            starts.append(pos)
            pos += len(ln) + 1
        spans: list[tuple[int, int]] = []
        for i, ln in enumerate(lines):
            if not ln.strip() or not (self.has_terms(ln) or self.has_cue(ln)):
                continue
            mid = starts[i] + len(ln) // 2
            lo, hi = max(0, mid - WINDOW_CHARS // 2), min(len(text), mid + WINDOW_CHARS // 2)
            if spans and lo <= spans[-1][1]:
                spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
            else:
                spans.append((lo, hi))
            if len(spans) > MAX_WINDOWS:
                break
        out = []
        for lo, hi in spans[:MAX_WINDOWS]:
            piece = text[lo:hi]
            if lo > 0 and " " in piece[:40]:
                piece = piece[piece.index(" ") + 1:]
            if hi < len(text) and " " in piece[-40:]:
                piece = piece[:piece.rindex(" ")]
            piece = re.sub(r"[ \t]+", " ", piece).strip()
            if piece:
                out.extend(pack_lines(piece, BLOCK_CHARS))
        return out

    def tracker_rows(self, att: _AttInfo, sent: set[str], unit_cands: list[dict]) -> tuple[list[str], list[str], int]:
        """(rows that match, their `sent` keys, how many more matched past MAX_TRACKER_ROWS or TRACKER_CHARS:
        not sent, and counted so the ask can say so)."""
        rows: list[str] = []
        keys: list[str] = []
        over, used = 0, 0
        for line in _tracker_lines(att.text):
            line = fit_row(line)
            if not (self.all_rows or self.has_terms(line) or _names_candidate(line, unit_cands)):
                continue
            key = tracker_key(self.mask(line))
            if key in sent or key in keys:
                continue
            if over or len(rows) >= MAX_TRACKER_ROWS or (rows and used + len(line) > TRACKER_CHARS):
                over += 1
                continue
            rows.append(line)
            keys.append(key)
            used += len(line)
        return rows, keys, over

    # ------------------------------------------------------------------ sizes
    def att_tokens(self, att: _AttInfo, sent: set[str], cands: list[dict]) -> int:
        note, pieces, _ = self.att_content(att, sent, cands)
        return self.tokens("att_header", f"Attachment: {att.filename} (in E000) {note}") + \
            sum(self.tokens(p.kind, p.text) for p in pieces)

    def msg_tokens(self, m: _Msg, seen_blobs: set[str], cands: list[dict] | None = None) -> int:
        n = self.tokens("header", m.header) + sum(self.tokens(p.kind, p.text) for p in m.pieces)
        for att in m.atts:
            if att.blob in seen_blobs:
                n += self.tokens("att_header", f"Attachment: {att.filename} (in E000) " + SAME_FILE.format(m=0))
            else:
                n += self.att_tokens(att, self.sent, cands or [])
        return n


def _list(v) -> list:
    try:
        x = json.loads(v or "[]")
        return x if isinstance(x, list) else []
    except ValueError:
        return []


_SHEET_LINE = re.compile(r"^\s*\[Sheet: (.*)\]\s*$")


def _tracker_lines(text: str) -> list[str]:
    """Tracker (spreadsheet) text -> one line per row: a table's rows as "Header: value | Header: value" under
    the header of their own table, a text row (a title, a note) as its cells. A sheet starts after a "[Sheet:
    name]" line (doctext's marker); on a named sheet every line starts with "Sheet: name | ", so a row keeps the
    month or status its tab is named for. Tables are found as for the index (sheets' generic reading: title rows
    above a header, several tables in a sheet, a header that changes part-way down); a blank line is a blank
    row. Header rows, and rows repeating them, are not lines. Empty cells are left out."""
    from . import sheets
    out: list[str] = []
    for name, rows in _text_sheets(text):
        lead = f"Sheet: {name} | " if name else ""
        for seg in sheets._segments(rows):
            for _, cells, role in seg.rows:
                if role == "header":
                    continue
                if seg.kind == "table":
                    head = seg.header
                    line = " | ".join(f"{head[i] if i < len(head) else f'Column {i + 1}'}: {v}"
                                      for i, v in enumerate(cells) if v)
                else:
                    line = sheets.text_line(cells)
                if line:
                    out.append(lead + line)
    return out


def _text_sheets(text: str) -> list[tuple[str, list[tuple[int, list[str]]]]]:
    """(sheet name, rows as (line number, cells)) of each sheet of a spreadsheet's text; cells as doctext wrote
    them (doctext.split_row: a leading "| " is an empty first cell)."""
    out: list[tuple[str, list[tuple[int, list[str]]]]] = [("", [])]
    n = 0
    for raw in text.split("\n"):
        n += 1
        m = _SHEET_LINE.match(raw)
        if m:
            out.append((m.group(1).strip(), []))
            n = 0
            continue
        cells = doctext.split_row(raw)
        if any(cells):
            out[-1][1].append((n, cells))
    return [(name, rows) for name, rows in out if rows]


def _names_candidate(line: str, cands: list[dict]) -> bool:
    low = set(name_tokens(line))
    lt = line.lower()
    for c in cands:
        toks = set(name_tokens(c.get("name", "")))
        if len(toks) >= 2 and toks <= low:
            return True
        if any(e and e.lower() in lt for e in c.get("emails", [])):
            return True
        if set(c.get("phones", [])) & set(phones_in(line)):
            return True
    return False


def _header_subject(header: str) -> str:
    """The subject of a header line, without RE:/FW: and case, to compare one email's with the one before."""
    k = header.rfind(SUBJECT_PART)
    return loose(strip_subject_prefixes(header[k + len(SUBJECT_PART):])) if k >= 0 else ""


# --------------------------------------------------------------------------------------------- numbering

class _Numberer:
    """Turns kept emails into numbered units, part by part."""

    def __init__(self, b: _Builder, ranked: Ranked, title: str, *, start_unit: int, start_e: int, start_a: int,
                 dropped: int, cands: list[dict]):
        self.b = b
        self.ranked = ranked
        self.title = title
        self.next_unit, self.next_e, self.next_a = start_unit, start_e, start_a
        self.dropped = dropped
        self.cands = cands
        self.units: list[Unit] = []
        self.blocks: list[Block] = []
        # what was left out of the units, by unit (counts and file blobs only): emails of a long conversation
        # (on its first unit), matching tracker rows past the cap, files that could not be read or were read
        # only in part. The ask adds them up for the conversations it read and tells the person.
        self.left: dict[str, dict] = {}
        self._pending: dict = {}

    def emit(self, msgs: list[_Msg], part: int) -> None:
        """One unit from these emails (all of them fit)."""
        unit_id = f"U{self.next_unit}"
        self.next_unit += 1
        blocks: list[Block] = []
        in_unit: dict[str, int] = {}
        sigs: set[str] = set()
        prev: str | None = None
        for m in msgs:
            subject = _header_subject(m.header)
            blocks += self.message_blocks(m, unit_id, in_unit, same_subject=subject == prev, sigs=sigs)
            prev = subject
        self.finish(unit_id, part, msgs, blocks)

    def emit_split(self, m: _Msg, part: int) -> int:
        """An email too long for one unit: its blocks over several units, its header (and the header of an
        attachment that is cut in two) repeated at the top of each. Returns the next part number."""
        all_blocks = self.message_blocks(m, "", {})
        head = all_blocks[0]
        head_size = self.b.tokens(head.kind, head.text, head.block_id)
        cur: list[Block] = []
        size = head_size
        att_head: Block | None = None
        for blk in all_blocks[1:]:
            t = self.b.tokens(blk.kind, blk.text, blk.block_id)
            if cur and size + t > self.b.unit_tokens:
                self._split_unit(m, part, head, cur)
                part += 1
                cur, size = [], head_size
                if blk.kind != "att_header" and att_head is not None:
                    cur.append(att_head)
                    size += self.b.tokens(att_head.kind, att_head.text, att_head.block_id)
            if blk.kind == "att_header":
                att_head = blk
            cur.append(blk)
            size += t
        self._split_unit(m, part, head, cur)
        return part + 1

    def _split_unit(self, m: _Msg, part: int, head: Block, body: list[Block]) -> None:
        unit_id = f"U{self.next_unit}"
        self.next_unit += 1
        blocks = [Block(block_id=b.block_id, unit_id=unit_id, item_id=b.item_id, blob=b.blob, kind=b.kind,
                        seq=i, text=b.text) for i, b in enumerate([head, *body])]
        self.finish(unit_id, part, [m], blocks)

    def message_blocks(self, m: _Msg, unit_id: str, in_unit: dict[str, int], *, same_subject: bool = False,
                       sigs: set[str] | None = None) -> list[Block]:
        """One email's blocks. Fewer tokens, nothing lost: a reply whose subject is the one just before it in
        the unit is sent without it (the first email of every unit keeps its subject, so a value read from
        it can still be checked there), and a signature already sent in the unit is not sent again."""
        e = self.next_e
        self.next_e += 1
        mask = self.b.mask
        header = m.header
        if same_subject and (k := header.rfind(SUBJECT_PART)) >= 0:
            header = header[:k]
        out = [Block(f"E{e}.B0", unit_id, m.item_id, None, "header", 0, mask(header))]
        pieces = m.pieces
        if sigs is not None:
            pieces = [p for p in pieces if p.kind != "signature" or p.text not in sigs]
            sigs.update(p.text for p in pieces if p.kind == "signature")
        for n, p in enumerate(pieces, start=1):
            out.append(Block(f"E{e}.B{n}", unit_id, m.item_id, None, p.kind, 0, mask(p.text)))
        pend = self._pending
        for blob in m.unreadable:
            if blob not in pend.setdefault("atts", []):
                pend["atts"].append(blob)
        for att in m.atts:
            if att.blob in in_unit:
                note = SAME_FILE.format(m=in_unit[att.blob])
                pieces: list[_Piece] = []
            else:
                note, pieces, keys = self.b.att_content(att, self.b.sent, self.cands, pend)
                if not pieces:
                    continue          # nothing in it matched after all (or every tracker row was sent before)
                self.b.sent.update(keys)
                in_unit[att.blob] = self.next_a
                if att.status == "truncated" and att.blob not in pend.setdefault("part", []):
                    pend["part"].append(att.blob)
            a = self.next_a
            self.next_a += 1
            out.append(Block(f"A{a}.B0", unit_id, m.item_id, att.blob, "att_header", 0,
                             mask(f"Attachment: {att.filename} (in E{e}) {note}")))
            for n, p in enumerate(pieces, start=1):
                out.append(Block(f"A{a}.B{n}", unit_id, m.item_id, att.blob, p.kind, 0, mask(p.text)))
        for i, blk in enumerate(out):
            blk.seq = i
        return out

    def finish(self, unit_id: str, part: int, msgs: list[_Msg], blocks: list[Block]) -> None:
        for i, blk in enumerate(blocks):
            blk.unit_id = unit_id
            blk.seq = i
        est = sum(self.b.tokens(b.kind, b.text, b.block_id) for b in blocks)
        multi = any(len(m.mention_keys) >= 2 for m in msgs)
        cids = sorted({c for m in msgs for c in m.cids} | set(self.ranked.cids))
        match = self.ranked.match + (f"; +{self.dropped} more messages not read" if self.dropped else "")
        left = {k: x for k, x in self._pending.items() if x}
        if self.dropped and not self.units:
            left["emails"] = self.dropped           # told once, on the conversation's first unit
        if left:
            self.left[unit_id] = left
        self._pending = {}
        days = sorted(m.date[:10] for m in msgs if m.date)
        self.units.append(Unit(
            unit_id=unit_id, conv=self.ranked.conv, part=part, rank=self.ranked.rank,
            item_ids=[m.item_id for m in msgs], blobs=sorted({b.blob for b in blocks if b.blob}),
            est_tokens=est, multi_candidate=multi, cids=cids, match=match, title=self.title,
            first_date=days[0] if days else "", last_date=days[-1] if days else "",
            text_sha=_sha("\n".join(f"{b.block_id}\t{b.text}" for b in blocks))))
        self.blocks += blocks


def _conversation_candidates(conn: sqlite3.Connection, msgs: list[_Msg], ranked: Ranked) -> list[dict]:
    cids = sorted({c for m in msgs for c in m.cids} | set(ranked.cids))
    if not cids:
        return []
    rows = conn.execute("SELECT name, emails, phones FROM ix.candidates WHERE cid IN (SELECT value FROM json_each(?))",
                        (json.dumps(cids),))
    return [{"name": r[0] or "", "emails": _list(r[1]), "phones": _list(r[2])} for r in rows]


def build_units(conn: sqlite3.Connection, blobs_dir: Path, ranked: list[Ranked], plan: Plan, masker: Masker, *,
                unit_tokens: int, resume_tokens: int, cpt: float, start_unit: int, start_e: int, start_a: int,
                sent: set[str], left_out: dict | None = None,
                deep: bool = False) -> tuple[list[Unit], list[Block], list[ItemMeta]]:
    """Units, blocks and item metadata for these ranked conversations, in rank order. `sent` holds the blobs
    of resumes already sent whole and the keys of tracker rows already sent in this ask; it is updated in
    place. Attachment text comes from the index (ix.att_text), so `blobs_dir` is not read. left_out: gets, by
    unit id, what was left out of that unit ({"emails", "tracker_rows": counts, "atts", "part": file blobs}).
    deep: In depth, everything is sent (see _Builder)."""
    b = _Builder(conn, plan, masker, unit_tokens=unit_tokens, resume_tokens=resume_tokens, cpt=cpt, sent=sent,
                 deep=deep)
    units: list[Unit] = []
    blocks: list[Block] = []
    item_ids: list[int] = []
    nu, ne, na = start_unit, start_e, start_a
    for r in ranked:
        msgs, dropped = b.conversation(r)
        if not msgs:
            continue
        cands = _conversation_candidates(conn, msgs, r)
        title = b.mask(strip_subject_prefixes(r.title or "") or r.title or "")
        num = _Numberer(b, r, title, start_unit=nu, start_e=ne, start_a=na, dropped=dropped, cands=cands)
        part = 1
        group: list[_Msg] = []
        size = 0
        seen: set[str] = set()
        for m in msgs:
            t = b.msg_tokens(m, seen, cands)
            if t > b.unit_tokens:
                if group:
                    num.emit(group, part)
                    part += 1
                    group, size, seen = [], 0, set()
                part = num.emit_split(m, part)
                continue
            if group and size + t > b.unit_tokens:
                num.emit(group, part)
                part += 1
                group, size, seen = [], 0, set()
                t = b.msg_tokens(m, seen, cands)
            group.append(m)
            size += t
            seen.update(a.blob for a in m.atts)
        if group:
            num.emit(group, part)
        units += num.units
        blocks += num.blocks
        if left_out is not None:
            left_out.update(num.left)
        item_ids += [m.item_id for m in msgs]
        nu, ne, na = num.next_unit, num.next_e, num.next_a
    return units, blocks, item_metas(conn, item_ids)


def email_start(r, word: str = "", chars: int = 40_000) -> tuple[str, bool]:
    """A long HTML email as email_body reads it, but only its first part, as far as the first `word` and a little
    after: for a line of a list, which shows a few words of it. With it, whether the part that is ever read holds the
    word at all. ("", True) when the email is short: read it whole."""
    if r["body_kind"] not in ("html", "rtf-html"):
        return "", True
    try:
        source = zlib.decompress(r["raw_html"]).decode("utf-8", "replace") if r["raw_html"] else r["body_html"] or ""
    except zlib.error:
        return "", True
    if len(source) <= 2 * chars:
        return "", True
    holds = not word
    if word and (m := re.compile(r"(?<![\w<])" + re.escape(word), re.I).search(source, 0, HTML_LIMIT)):
        chars, holds = max(chars, m.start() + chars), True
    return htmlsafe.unwrap_safelinks(html_table_text(source[:chars]) or full_text(r)), holds


def email_body(r) -> str:
    """An email's text as every Ask reading uses it: an HTML body with its tables kept as "Header: value" rows,
    else the plain text. Where each link points stays after its words ("Download the file (https://…)"): when
    the plain text leaves out the addresses the HTML links to (a body made from the HTML has none), the HTML's
    own words are read, with them. Outlook Safe Links are read as the addresses they guard.
    r: a row with body_kind, raw_html, body_html, body_text and body_full."""
    if r["body_kind"] in ("html", "rtf-html"):
        html = None
        try:
            if r["raw_html"]:
                html = zlib.decompress(r["raw_html"]).decode("utf-8", "replace")
        except zlib.error:
            html = None
        source = html or r["body_html"] or ""
        converted = html_table_text(source)
        if converted:
            return htmlsafe.unwrap_safelinks(converted)
        plain = full_text(r)
        if htmlsafe.links_missing(source, plain):
            linked = htmlsafe.html_to_text(source[:HTML_LIMIT], links=True)
            if linked.strip():
                return htmlsafe.unwrap_safelinks(linked)
        return htmlsafe.unwrap_safelinks(plain)
    return htmlsafe.unwrap_safelinks(full_text(r))


def item_metas(conn: sqlite3.Connection, item_ids: list[int]) -> list[ItemMeta]:
    """Source details of these items (date, sender, the first 6 recipients, subject, folder, attachment
    names), for every item a row or a source can cite."""
    ids = sorted(set(int(i) for i in item_ids))
    if not ids:
        return []
    arg = json.dumps(ids)
    recips: dict[int, list[str]] = {}
    for item_id, name, email in conn.execute(
            """SELECT item_id, name, email FROM recipients WHERE item_id IN (SELECT value FROM json_each(?))
               AND kind IN ('to','cc') ORDER BY item_id, CASE kind WHEN 'to' THEN 0 ELSE 1 END, rowid""", (arg,)):
        recips.setdefault(item_id, []).append(_person(name, email))
    out = []
    for r in conn.execute(
            """SELECT i.id, i.date, i.sender_name, i.sender_email, i.subject, i.att_names, f.path
               FROM items i LEFT JOIN folders f ON f.id = i.folder_id
               WHERE i.id IN (SELECT value FROM json_each(?)) ORDER BY i.id""", (arg,)):
        out.append(ItemMeta(item_id=r[0], date=r[1] or "", sender=_person(r[2], r[3]),
                            recipients=_people_list(recips.get(r[0], [])), subject=(r[4] or "")[:200],
                            folder=r[6] or "", att_names=r[5] or ""))
    return out
