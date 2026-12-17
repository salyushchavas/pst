"""Checks every value the AI claimed against the block it cited, with no AI.

A value is kept only when its words are found in the cited block (or the next paragraph; a client, vendor or job
also in the same email's own text or subject), the row's name is where the row says it is, the value sits in an
email about that candidate, and, when an email talks about several candidates, the value is on this candidate's
line (or said of a list that names them) rather than anyone else's. A date that is only the time a header block
starts with (when the email was sent) stays verified but is marked SENT_DATE, and the table never shows it as a
stated date. Code facts (from an email header, a submission subject or a resume) are built here too, each with
its source.

The result never depends on the order of rows or facts in the model's output.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field as dc_field
from datetime import date, timedelta
from functools import lru_cache

from . import classify, cues, indexdb, skills, textutil
from .askstore import Block, Fact, Link, Plan, Unit

CANDIDATE_FIELDS = frozenset({"candidate_email", "candidate_phone", "rate", "rate_terms", "work_authorization",
                              "start_date", "end_date", "event", "event_date", "location"})
CONVERSATION_FIELDS = frozenset({"technology", "job_title", "vendor", "prime_vendor", "implementation_partner",
                                 "end_client", "recruiter_name", "recruiter_email", "vendor_contact_name",
                                 "vendor_contact_email", "job_id", "note", "col_1", "col_2", "col_3", "col_4"})
COMPANY_FIELDS = frozenset({"vendor", "prime_vendor", "implementation_partner", "end_client"})
EMAIL_FIELDS = frozenset({"candidate_email", "recruiter_email", "vendor_contact_email"})
PHONE_FIELDS = frozenset({"candidate_phone"})
DATE_FIELDS = frozenset({"event_date", "start_date", "end_date"})
NAME_FIELDS = frozenset({"candidate_name", "recruiter_name", "vendor_contact_name"})
SIGNATURE_WEAK_FIELDS = COMPANY_FIELDS | {"technology", "job_title"}
VERIFIED = ("ok", "ok_near")
CODE_ORIGINS = ("header", "resume", "subject", "tracker")

NAME_WINDOW = 80          # every token of a name must fall inside this many characters
QUOTE_CONTEXT = 60        # characters kept on each side of a value in its quote
QUOTE_MAX = 200
VALUE_MAX = 200
ROLE_LOCALS = frozenset({"jobs", "hr", "info", "noreply", "no-reply", "careers", "recruiting", "recruitment",
                         "support", "admin", "team"})

# Plain reasons shown in Needs review, by verdict. `reason()` picks the more exact one where it can.
REASONS = {
    "not_found": "the value is not in the email it came from",
    "bad_cite": "the AI pointed at text that is not in what it read",
    "far": "may belong to another candidate",
    "no_cue": "the email does not say this happened",
    "bad_value": "not a usable value",
    "weak": "found only in an email signature",
}
_NAME_NOT_FOUND = "name not found where cited"
_OWN_COMPANY = "your own company"
_OWN_PERSON = "someone at your own company, not the vendor's"
VENDOR_CONTACT_FIELDS = frozenset({"vendor_contact_name", "vendor_contact_email"})
_NOT_ABOUT = "not in an email about this candidate"
_OTHER_CONV = "from another conversation"
_SOMEONE_ELSES = "this address or phone belongs to someone else in the email"
_OWN_SIDE = "an address of your own company or a shared mailbox"
# Kept on a verified date that is only the time a header block starts with: when the email was sent, not a date
# the email states. table.py never shows it as a stated date (see is_sent_date).
SENT_DATE = "the date the email was sent"
# Kept on a date the code read from the email's own sentence in place of the sent time the AI cited; Sources
# label it apart from a value the AI cited (table._check_of).
STATED_DATE = "the date this email's own sentence gives"

# Values one sentence can state for everyone it lists ("Both have joined on 04/01/2024:").
_SHARED_FIELDS = frozenset({"event", "event_date", "start_date", "end_date", "rate_terms"})
# Values an email often states once for everything in it (its subject, a line above a table), while the model
# cites the candidate's own line or row: these are also looked for in the rest of the cited email.
_EMAIL_WIDE_FIELDS = COMPANY_FIELDS | {"job_title", "job_id"}
_MAX_OCCURRENCES = 12
_ABBREVIATIONS = frozenset({"inc", "ltd", "corp", "llc", "co", "mr", "mrs", "ms", "dr", "jr", "sr", "st", "no", "vs",
                            "etc", "approx"})
_HARD_BREAK = re.compile(r"[\n;|\u2022]")
_SENTENCE_END = re.compile(r"([A-Za-z]+)?[.!?](?=\s+[A-Z0-9(])")

_BLOCK_ID = re.compile(r"^([EA]\d+)\.B(\d+)$")
_MASKED = re.compile(r"\[(?:SSN|DOB|PASSPORT|DL|BANK|CARD|ITIN|A_NUMBER|I94|VISA_NO)\]")
_IN_EMAIL = re.compile(r"\(in (E\d+)\)")
_HEADER_ADDR = re.compile(r"<([^<>\s]+@[^<>\s]+)>")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_HOURLY = re.compile(r"(?i)(?:/\s*h(?:ou)?r\b|\bper\s*h(?:ou)?r\b|\bhourly\b|\bp/?h\b|\bhr\b|\bhour\b)")
_ANNUAL = re.compile(r"(?i)(?:\d\s*k\b|\bk\b|\bannum\b|\bannual(?:ly)?\b|\bper\s*year\b|/\s*y(?:ea)?r\b|"
                     r"\byearly\b|\bp\.?a\.?\b|\blpa\b|\bsalary\b)")
_EVENT_SYNONYMS = {"started": "start", "starting": "start", "joined": "start", "join": "start", "onboarded": "start",
                   "placement": "placed", "place": "placed", "submission": "submitted", "submit": "submitted",
                   "interviewed": "interview", "interviews": "interview", "offered": "offer",
                   "accepted": "offer_accepted", "offer_accept": "offer_accepted", "ended": "end",
                   "rejection": "rejected", "declined": "rejected", "withdraw": "withdrawn", "withdrew": "withdrawn",
                   "req": "requirement", "job": "requirement", "timesheet": "working", "timesheets": "working",
                   "invoice": "working", "invoiced": "working", "billing": "working"}


@dataclass(slots=True)
class VerifyContext:
    blocks: dict[str, Block]              # every block of the batch's units
    units: dict[str, Unit]
    item_dates: dict[int, date]           # every item in the batch (from items_meta); attachments use the parent's
    doc_types: dict[int, str]             # item_id -> doc_type (ix.item_flags)
    candidates: dict[int, dict]           # cid -> {"name","name_key","emails","phones","blob"} for the units' cids
    owner_email: str
    owner_domain: str
    owner_names: list[str]
    plan: Plan
    _cache: dict = dc_field(default_factory=dict, repr=False)


# ---------------------------------------------------------------------------------------------------------------
# Loose matching with positions: casefolded, accents removed, only letters and digits, mapped back to the text.

@lru_cache(maxsize=4096)
def _fold(ch: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", ch.casefold()) if c.isalnum())


def _loose(s: str) -> str:
    return "".join(_fold(c) for c in s or "")


class _Loose:
    """The loose form of a text plus, for every loose character, where it came from and whether a word
    starts or ends there. Matches are only accepted on whole words."""
    __slots__ = ("s", "pos", "starts", "ends")

    def __init__(self, text: str):
        chars: list[str] = []
        pos: list[int] = []
        starts: set[int] = set()
        ends: set[int] = set()
        in_word = False
        n = len(text)
        for i, ch in enumerate(text):
            if unicodedata.combining(ch):
                continue                      # an accent stays part of its word
            if not ch.isalnum():
                in_word = False
                continue
            folded = _fold(ch)
            if not in_word:
                starts.add(len(chars))
            in_word = True
            for c in folded:
                chars.append(c)
                pos.append(i)
            j = i + 1
            while j < n and unicodedata.combining(text[j]):
                j += 1
            if j >= n or not text[j].isalnum():
                ends.add(len(chars))
        self.s = "".join(chars)
        self.pos = pos
        self.starts = starts
        self.ends = ends

    def find(self, needle: str) -> list[tuple[int, int]]:
        """Spans in the original text where `needle` (already loose) matches whole words."""
        out: list[tuple[int, int]] = []
        if not needle:
            return out
        k = self.s.find(needle)
        while k >= 0:
            e = k + len(needle)
            if k in self.starts and e in self.ends:
                out.append((self.pos[k], self.pos[e - 1] + 1))
            k = self.s.find(needle, k + 1)
        return out


def _lx(ctx: VerifyContext | None, key: str, text: str) -> _Loose:
    if ctx is None:
        return _Loose(text)
    cache = ctx._cache.setdefault("loose", {})
    hit = cache.get(key)
    if hit is None:
        hit = cache[key] = _Loose(text)
    return hit


def _tokens(name: str) -> list[str]:
    out: list[str] = []
    for t in textutil.name_tokens(name or ""):
        lt = _loose(t)
        if lt and lt not in out:
            out.append(lt)
    return out


def _name_window(tokens: list[str], lx: _Loose) -> tuple[int, int] | None:
    """The first span of at most NAME_WINDOW characters holding every token, in any order."""
    if not tokens:
        return None
    hits: list[tuple[int, int, int]] = []
    for ti, tok in enumerate(tokens):
        spans = lx.find(tok)
        if not spans:
            return None
        hits.extend((s, e, ti) for s, e in spans)
    hits.sort()
    need = len(tokens)
    have: dict[int, int] = {}
    left = 0
    for right, (_, _, ti) in enumerate(hits):
        have[ti] = have.get(ti, 0) + 1
        while len(have) == need:
            start = hits[left][0]
            end = max(h[1] for h in hits[left:right + 1])
            if end - start <= NAME_WINDOW:
                return start, end
            lt = hits[left][2]
            have[lt] -= 1
            if not have[lt]:
                del have[lt]
            left += 1
    return None


def anchor_ok(about: str, text: str) -> tuple[int, int] | None:
    """Span where every name token of `about` appears within 80 characters (loose, any order), or None."""
    return _name_window(_tokens(about), _Loose(text or ""))


# ---------------------------------------------------------------------------------------------------------------
# Value checks

def _money(s: str) -> tuple[float | None, str | None]:
    """(amount, unit) of a pay rate as written: unit is "hour", "year" or None."""
    m = _NUMBER.search(s or "")
    if not m:
        return None, None
    try:
        amount = float(m.group(0).replace(",", ""))
    except ValueError:
        return None, None
    tail = s[m.end():m.end() + 3]
    if re.match(r"\s?[kK]\b", tail):
        amount *= 1000
    unit = "hour" if _HOURLY.search(s) else ("year" if _ANNUAL.search(s) else None)
    return amount, unit


def _text_span(value: str, text: str, lx: _Loose | None = None) -> tuple[int, int] | None:
    needle = _loose(value)
    if not needle:
        return None
    spans = (lx or _Loose(text)).find(needle)
    return spans[0] if spans else None


def _email_span(value: str, text: str) -> tuple[int, int] | None:
    found = textutil.emails_in(value or "")
    if len(found) != 1:
        return None
    addr = found[0]
    if addr not in textutil.emails_in(text or ""):
        return None
    k = (text or "").lower().find(addr)
    return (k, k + len(addr)) if k >= 0 else None


def _phone_span(value: str, text: str) -> tuple[int, int] | None:
    target = textutil.norm_phone(value or "")
    if not target or target not in textutil.phones_in(text or ""):
        return None
    for m in textutil.PHONE_RE.finditer(text):
        if textutil.norm_phone(m.group(0)) == target:
            return m.start(), m.end()
    digits = re.sub(r"\D", "", value)
    k = text.find(digits[-7:]) if len(digits) >= 7 else -1
    return (k, k + 7) if k >= 0 else (0, 0)


def _rate_span(value: str, text: str) -> tuple[int, int] | None:
    amount, unit = _money(value)
    if amount is None:
        return _text_span(value, text)
    for s, e, written in textutil.money_in(text or ""):
        t_amount, t_unit = _money(written)
        if t_amount is None or abs(t_amount - amount) > 0.005:
            continue
        if t_unit is None:
            # The unit may follow the amount ("$68 per hour" read as "$68"); look just after it.
            t_unit = _money(text[s:e + 12])[1]
        if unit and t_unit and unit != t_unit:
            continue
        return s, e
    # A spreadsheet row or a "Rate: 65" line gives the number alone under a rate heading ("PO Rate: 65",
    # "Billing Rate: 120K/PA"): there the heading says it is a rate.
    for m in _RATE_CELL.finditer(text or ""):
        cell, start = m.group(2).rstrip(), m.start(2)
        whole, whole_unit = _money(cell)
        if unit and whole_unit and unit != whole_unit:
            continue
        for n in _NUMBER.finditer(cell):
            if abs(float(n.group().replace(",", "")) - amount) <= 0.005:
                return start + n.start(), start + n.end()
        if whole is not None and abs(whole - amount) <= 0.005:          # "120K/PA" read as 120000 a year
            return start, start + len(cell)
    return None


_RATE_CELL = re.compile(r"(?im)(?:^|\|)[ \t]*([^:|\n]{0,40}\brates?\b[^:|\n]{0,20}):[ \t]*([^|\n]*)")
_NUMBER = re.compile(r"(?<![\d.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d])|(?<![\d.,])\d+(?:\.\d+)?(?![\d])")


def _date_span(value: str, text: str, ref: date) -> tuple[int, int] | None:
    span = _text_span(value, text)
    if span:
        return span
    wanted = textutil.parse_date(value or "", ref)
    if wanted is None:
        return None
    for s, e, d in textutil.dates_in(text or "", ref):
        if d == wanted:
            return s, e
    return None


def norm_event(value: str) -> str | None:
    """The EVENTS code a model wrote: a code ("offer_accepted"), a word ("Started") or a cue phrase from the
    email ("has joined", "start date confirmed", "accepted the offer"); None when it names no event."""
    v = re.sub(r"[\s\-]+", "_", (value or "").strip().casefold()).strip("_.")
    if v in cues.EVENTS:
        return v
    if v in _EVENT_SYNONYMS:
        return _EVENT_SYNONYMS[v]
    return _event_of_phrase(value or "")


def _event_of_phrase(value: str) -> str | None:
    """The event whose cue phrase best matches a short phrase: the longest strong cue in it, else the longest
    weak cue, else the one event its words name."""
    text = textutil.norm(value)
    if not text or len(text) > 60:
        return None
    for table in (cues.STRONG_CUES, cues.WEAK_CUES):
        best: tuple[int, str] | None = None
        for event, phrases in table.items():
            for phrase in phrases:
                if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text) and (best is None or
                                                                                    len(phrase) > best[0]):
                    best = (len(phrase), event)
        if best is not None:
            return best[1]
    words = set(re.findall(r"[a-z]+", text))
    found = {w for w in words if w in cues.EVENTS and w != "other"} | {_EVENT_SYNONYMS[w] for w in words
                                                                        if w in _EVENT_SYNONYMS}
    return found.pop() if len(found) == 1 else None


def _cue_span(event: str, text: str) -> tuple[int, int]:
    low = (text or "").casefold()
    for phrase in tuple(cues.STRONG_CUES.get(event, ())) + tuple(cues.WEAK_CUES.get(event, ())):
        m = re.search(r"(?<![a-z0-9])" + re.escape(phrase.casefold()) + r"(?![a-z0-9])", low)
        if m:
            return m.start(), m.end()
    return 0, 0


def _tech_span(value: str, text: str) -> tuple[int, int] | None:
    skill = skills.resolve(value or "")
    if skill is None:
        return _text_span(value, text)
    if skill.family not in skills.scan(text or ""):
        return None
    low = (text or "").casefold()
    k = low.find((value or "").strip().casefold())
    if k >= 0:
        return k, k + len(value.strip())
    span = _text_span(value, text)
    if span:
        return span
    for word in (skill.label,) + tuple(skill.aliases):
        k = low.find(word.casefold())
        if k >= 0:
            return k, k + len(word)
    return 0, 0


def check_value(field: str, value: str, text: str, ref: date) -> tuple[int, int] | None:
    """Span of `value` in `text` under the field's rule, or None. Events are checked for a cue only here;
    verify_rows also applies the email's document type."""
    if field in EMAIL_FIELDS:
        return _email_span(value, text)
    if field in PHONE_FIELDS:
        return _phone_span(value, text)
    if field == "rate":
        return _rate_span(value, text)
    if field in DATE_FIELDS:
        return _date_span(value, text, ref)
    if field == "event":
        ev = norm_event(value)
        if ev is None:
            return None
        if ev == "other":
            return 0, 0
        return _cue_span(ev, text) if cues.event_cue_ok(ev, text or "", None) else None
    if field == "technology":
        return _tech_span(value, text)
    if field in NAME_FIELDS:
        # Names may be written in another order ("Varmaan, Nikhil"); every token must be within 80 chars.
        return _name_window(_tokens(value), _Loose(text or ""))
    return _text_span(value, text)


_RELATIVE_DAYS = {"today": 0, "tonight": 0, "this morning": 0, "this afternoon": 0, "this evening": 0,
                  "yesterday": -1, "tomorrow": 1}


def value_norm(field: str, value: str, ref: date | None) -> str:
    v = (value or "").strip()
    if field in PHONE_FIELDS:
        return textutil.norm_phone(v) or textutil.norm(v)
    if field in EMAIL_FIELDS:
        found = textutil.emails_in(v)
        return found[0] if found else v.lower()
    if field in DATE_FIELDS:
        d = textutil.parse_date(v, ref) if ref else None
        if d is None and ref is not None and textutil.norm(v) in _RELATIVE_DAYS:
            # "has joined today": the day the email was sent (the user's day, see context), not the word.
            d = ref + timedelta(days=_RELATIVE_DAYS[textutil.norm(v)])
        return d.isoformat() if d else textutil.norm(v)
    if field == "rate":
        return re.sub(r"\s+", " ", v)
    if field == "event":
        return norm_event(v) or textutil.norm(v)
    if field == "technology":
        skill = skills.resolve(v)
        return skill.label if skill else textutil.norm(v)
    return textutil.norm(v)


def _quote(text: str, s: int, e: int) -> tuple[str, int, int]:
    """The value with up to 60 characters each side, cut at word boundaries, at most 200 characters.
    Returns (quote, start, end) with start/end giving the value inside the quote."""
    text = text or ""
    s, e = max(0, min(s, len(text))), max(0, min(e, len(text)))
    a, b = max(0, s - QUOTE_CONTEXT), min(len(text), e + QUOTE_CONTEXT)
    if a > 0:
        sp = text.find(" ", a, s)
        a = sp + 1 if sp != -1 else a
    if b < len(text):
        sp = text.rfind(" ", e, b)
        b = sp if sp != -1 else b
    while b - a > QUOTE_MAX:
        if s - a > b - e:
            a += 1
        else:
            b -= 1
    raw = re.sub(r"[\r\n\t]", " ", text[a:b])
    lead = len(raw) - len(raw.lstrip())
    q = raw.strip()
    qs = max(0, min(len(q), s - a - lead))
    qe = max(qs, min(len(q), e - a - lead))
    return q, qs, qe


# ---------------------------------------------------------------------------------------------------------------
# The batch: blocks grouped per email and attachment

class _Batch:
    def __init__(self, ctx: VerifyContext):
        self.ctx = ctx
        self.by_prefix: dict[str, list[Block]] = {}
        for b in ctx.blocks.values():
            m = _BLOCK_ID.match(b.block_id)
            if m:
                self.by_prefix.setdefault(m.group(1), []).append(b)
        for blocks in self.by_prefix.values():
            blocks.sort(key=lambda b: _bnum(b.block_id))
        self.header_of_item: dict[int, str] = {}
        for prefix, blocks in self.by_prefix.items():
            if prefix.startswith("E"):
                for b in blocks:
                    if b.kind == "header" and b.item_id is not None:
                        self.header_of_item.setdefault(b.item_id, prefix)
        self.parent: dict[str, str] = {}
        for prefix, blocks in self.by_prefix.items():
            if prefix.startswith("A"):
                self.parent[prefix] = self._find_parent(blocks)

    def _find_parent(self, blocks: list[Block]) -> str:
        for b in blocks:
            if b.kind == "att_header":
                m = _IN_EMAIL.search(b.text or "")
                if m and m.group(1) in self.by_prefix:
                    return m.group(1)
        for b in blocks:
            if b.item_id is not None and b.item_id in self.header_of_item:
                return self.header_of_item[b.item_id]
        return ""

    def conv_of(self, block_id: str) -> str:
        """The conversation of the unit a block belongs to ("" when unknown)."""
        block = self.ctx.blocks.get(block_id)
        unit = self.ctx.units.get(block.unit_id) if block is not None else None
        return unit.conv if unit is not None else ""

    def conv_blocks(self, conv: str) -> list[Block]:
        units = {u for u, unit in self.ctx.units.items() if unit.conv == conv}
        return [b for b in self.ctx.blocks.values() if b.unit_id in units]

    def email_of(self, block_id: str) -> str:
        """The email (E prefix) a block belongs to; an attachment belongs to the email that carries it."""
        prefix = _prefix(block_id)
        if prefix.startswith("A"):
            return self.parent.get(prefix, "") or prefix
        return prefix

    def email_blocks(self, email: str) -> list[Block]:
        """Every block of one email, its attachments included."""
        out = list(self.by_prefix.get(email, []))
        for a, parent in self.parent.items():
            if parent == email:
                out.extend(self.by_prefix.get(a, []))
        return out

    def scope_blocks(self, block_id: str) -> list[Block]:
        """What linkage looks at: the cited email's blocks, or the cited attachment's blocks plus its
        email's header."""
        prefix = _prefix(block_id)
        if prefix.startswith("A"):
            out = list(self.by_prefix.get(prefix, []))
            parent = self.parent.get(prefix)
            head = self.ctx.blocks.get(f"{parent}.B0") if parent else None
            if head is not None:
                out.append(head)
            return out
        return list(self.by_prefix.get(prefix, []))

    def neighbours(self, block_id: str) -> list[Block]:
        prefix, n = _prefix(block_id), _bnum(block_id)
        return [b for b in self.by_prefix.get(prefix, []) if abs(_bnum(b.block_id) - n) == 1]

    def previous(self, block_id: str, k: int = 2) -> list[Block]:
        prefix, n = _prefix(block_id), _bnum(block_id)
        prev = [b for b in self.by_prefix.get(prefix, []) if n - k <= _bnum(b.block_id) < n]
        return sorted(prev, key=lambda b: -_bnum(b.block_id))

    def ref_date(self, block: Block) -> date:
        ctx = self.ctx
        item = block.item_id
        if item is None or item not in ctx.item_dates:
            head = ctx.blocks.get(f"{self.email_of(block.block_id)}.B0")
            if head is not None and head.item_id in ctx.item_dates:
                return ctx.item_dates[head.item_id]
            if head is not None:
                m = re.match(r"(\d{4}-\d{2}-\d{2})", head.text or "")
                if m:
                    try:
                        return date.fromisoformat(m.group(1))
                    except ValueError:
                        pass
            unit = ctx.units.get(block.unit_id)
            if unit and unit.last_date:
                try:
                    return date.fromisoformat(unit.last_date[:10])
                except ValueError:
                    pass
            return date(2000, 1, 1)
        return ctx.item_dates[item]

    def doc_type(self, block: Block) -> str | None:
        item = block.item_id
        if item is None:
            head = self.ctx.blocks.get(f"{self.email_of(block.block_id)}.B0")
            item = head.item_id if head is not None else None
        return self.ctx.doc_types.get(item) if item is not None else None

    def lx(self, block: Block) -> _Loose:
        return _lx(self.ctx, block.block_id, block.text or "")


def _prefix(block_id: str) -> str:
    return block_id.split(".", 1)[0]


def _bnum(block_id: str) -> int:
    m = _BLOCK_ID.match(block_id or "")
    return int(m.group(2)) if m else -1


def _s(v) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


# ---------------------------------------------------------------------------------------------------------------
# People mentioned in a batch: anchored rows and detected candidates

@dataclass(slots=True)
class _Who:
    key: str                      # row_key / name_key
    tokens: list[str]
    emails: set[str]
    phones: set[str]
    anchored: bool = False        # a row of this batch's output is about this person


def _who_spans(who: _Who, text: str, lx: _Loose) -> list[tuple[int, int, frozenset[str]]]:
    """Occurrences of a person in a text: each name token on its own (tagged with the token) and each email."""
    out: list[tuple[int, int, frozenset[str]]] = []
    for tok in who.tokens:
        if len(tok) >= 2:
            out.extend((s, e, frozenset({tok})) for s, e in lx.find(tok))
    low = text.lower()
    for addr in who.emails:
        k = low.find(addr)
        while k >= 0:
            out.append((k, k + len(addr), frozenset()))
            k = low.find(addr, k + 1)
    return out


def _mentions(who: _Who, text: str, lx: _Loose) -> bool:
    if _name_window(who.tokens, lx):
        return True
    low = text.lower()
    return any(a in low for a in who.emails)


def _gap(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(0, b[0] - a[1], a[0] - b[1])


# ---------------------------------------------------------------------------------------------------------------

@dataclass(slots=True)
class _RawFact:
    field: str
    value: str
    cite: str
    fact: Fact
    span: tuple[int, int] | None = None      # where the value was found, in the text of the block it was found in
    event: str | None = None                 # for an event: the code the email's words prove
    widened: bool = False                    # a company found in the email's own words, not where it was cited


@dataclass(slots=True)
class _RawRow:
    index: int
    about: str
    about_cite: str
    row_key: str
    tokens: list[str]
    anchored: bool
    anchor_span: tuple[int, int] | None
    facts: list[_RawFact]
    short: frozenset[str] = frozenset()      # name tokens the row is called by where cited ("Wendy" for
    #                                          Wendy Ashcombe), when the full name is written elsewhere


def _new_fact(task_id: int, grp: str, row: _RawRow, field: str, value: str, cite: str, round_: int) -> Fact:
    return Fact(fact_id=None, task_id=task_id, unit_id=None, grp=grp, row_key=row.row_key, about=row.about,
                field=field, value=value, value_norm="", cite=cite, block_id=None, item_id=None, blob=None,
                quote="", q_start=0, q_end=0, verdict="", origin="ai", round=round_)


def _set_note(f: Fact, note: str) -> None:
    """Keep the exact plain reason on the fact (stored with it; `reason()` shows it in Needs review)."""
    f.note = note


def _place(f: Fact, block: Block, span: tuple[int, int] | None, ref: date | None) -> None:
    f.block_id = block.block_id
    f.unit_id = block.unit_id
    f.item_id = block.item_id
    f.blob = block.blob
    if span is not None:
        f.quote, f.q_start, f.q_end = _quote(block.text or "", span[0], span[1])
    f.value_norm = value_norm(f.field, f.value, ref)


def _anchor_field(plan: Plan) -> str:
    return "job_title" if plan.row_kind == "requirement" else "candidate_name"


_PAIR = re.compile(r"^\s*([^/]{2,60}?)\s*/\s*([^/]{2,60}?)\s*$")


def split_pair(field: str, value: str) -> list[tuple[str, str]]:
    """Staffing emails write the partner and the end client joined by a slash ("Northwind/ Big Bank"): each
    goes to its own column, the client last. Any other value stays as it is."""
    m = _PAIR.match(value or "") if field in COMPANY_FIELDS else None
    if m is None or any(sum(ch.isalpha() for ch in part) < 2 for part in m.groups()):
        return [(field, value)]
    first, client = m.group(1).strip(), m.group(2).strip()
    return [("implementation_partner" if field == "end_client" else field, first), ("end_client", client)]


def verify_rows(raw: dict, ctx: VerifyContext, *, task_id: int, round_: int) -> list[Fact]:
    """Turn one EXTRACT answer into facts, each with a verdict. Nothing is dropped: unverified values are
    returned too, so Needs review can show them."""
    rows = raw.get("rows") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return []
    batch = _Batch(ctx)
    anchor_field = _anchor_field(ctx.plan)
    parsed: list[_RawRow] = []
    for index, r in enumerate(rows):
        if not isinstance(r, dict):
            continue
        about = _s(r.get("about")).strip()[:VALUE_MAX]
        cite = _s(r.get("about_cite")).strip()
        row_key = textutil.name_key(about) or textutil.loose(about)
        row = _RawRow(index, about, cite, row_key, _tokens(about), False, None, [])
        block = ctx.blocks.get(cite) if _BLOCK_ID.match(cite) else None
        if block is not None and row.tokens and row_key:
            row.anchor_span = _name_window(row.tokens, batch.lx(block))
            row.anchored = row.anchor_span is not None
        grp = f"{task_id}:{index}"
        facts = r.get("facts") if isinstance(r.get("facts"), list) else []
        has_anchor_fact = False
        for item in facts:
            if not isinstance(item, dict):
                continue
            fld, val, fc = _s(item.get("field")).strip(), _s(item.get("value")), _s(item.get("cite")).strip()
            if fld == anchor_field and _loose(val) == _loose(about):
                has_anchor_fact = True
            for fld2, val2 in split_pair(fld, val):
                row.facts.append(_RawFact(fld2, val2, fc, _new_fact(task_id, grp, row, fld2, val2.strip(), fc,
                                                                     round_)))
        if about and not has_anchor_fact:
            # The row's own name is a claim too: it becomes the anchor fact, so every row keeps its name and
            # an unanchored row still shows up in Needs review.
            row.facts.insert(0, _RawFact(anchor_field, about, cite,
                                         _new_fact(task_id, grp, row, anchor_field, about, cite, round_)))
        parsed.append(row)

    for row in parsed:
        block = ctx.blocks.get(row.about_cite) if _BLOCK_ID.match(row.about_cite) else None
        if block is not None and row.row_key and (len(row.tokens) == 1 or (row.tokens and not row.anchored)):
            _short_anchor(row, block, batch, parsed)

    people = _batch_people(parsed, batch)
    multi = _multi_emails(parsed, batch, people)
    out: list[Fact] = []
    for row in parsed:
        out.extend(_verify_row(row, batch, people, multi))
    out.extend(_header_facts(parsed, batch, task_id, round_))
    out.extend(_tracker_facts(parsed, batch, task_id, round_))
    return out


def _known_names(conv: str, rows: list[_RawRow], batch: _Batch) -> tuple[dict[str, tuple[list[str], str]],
                                                                         list[list[str]]]:
    """Full names (2+ tokens) known in one conversation of the batch: (the conversation's detected candidates
    and rows anchored by full name: key -> (tokens, name)), plus every name token set seen there, header
    display names included, to tell whether a first name could mean someone else."""
    ctx = batch.ctx
    known: dict[str, tuple[list[str], str]] = {}
    for unit in ctx.units.values():
        if unit.conv != conv:
            continue
        for cid in unit.cids or []:
            cand = ctx.candidates.get(cid) or {}
            name = cand.get("name") or ""
            key = cand.get("name_key") or textutil.name_key(name)
            toks = _tokens(name)
            if key and len(toks) >= 2:
                known.setdefault(key, (toks, name))
    for r in rows:
        if r.anchored and not r.short and len(r.tokens) >= 2 and batch.conv_of(r.about_cite) == conv:
            known.setdefault(r.row_key, (r.tokens, r.about))
    everyone = [toks for toks, _ in known.values()]
    for b in batch.conv_blocks(conv):
        if b.kind == "header":
            for label in ("From", "To", "Cc"):
                for name, _addr in _header_people(b.text or "", label):
                    toks = _tokens(name)
                    if len(toks) >= 2:
                        everyone.append(toks)
    return known, everyone


def _short_anchor(row: _RawRow, block: Block, batch: _Batch, rows: list[_RawRow]) -> None:
    """Replies often name a candidate by first name only ("Wendy has joined ..."). The row is anchored when the
    cited block holds part of the name, the full name is written elsewhere in the same conversation (or is a
    candidate found there), and no one else known in that conversation shares that part. A one-word `about`
    becomes the one full name it can mean there."""
    lx = batch.lx(block)
    present = [t for t in row.tokens if len(t) >= 3 and lx.find(t)]
    if not present:
        return
    conv = batch.conv_of(block.block_id)
    if not conv:
        return
    known, everyone = _known_names(conv, rows, batch)
    key, toks, name = row.row_key, row.tokens, row.about
    if len(row.tokens) == 1:
        fits = [(k, v) for k, v in known.items() if row.tokens[0] in v[0]]
        if len(fits) != 1:
            return
        key, (toks, name) = fits[0]
    elif key not in known and not any(_name_window(toks, batch.lx(b)) for b in batch.conv_blocks(conv)):
        return
    if any(set(other) != set(toks) and any(t in other for t in present) for other in everyone):
        return
    if key != row.row_key:
        row.row_key, row.tokens, row.about = key, list(toks), name
        for rf in row.facts:
            rf.fact.row_key, rf.fact.about = key, name
    row.short = frozenset(present)
    row.anchor_span = lx.find(present[0])[0]
    row.anchored = True


def _batch_people(rows: list[_RawRow], batch: _Batch) -> dict[str, _Who]:
    """Everyone a value could belong to: anchored rows and the units' detected candidates, by name key."""
    people: dict[str, _Who] = {}
    for row in rows:
        if row.anchored and row.row_key not in people:
            people[row.row_key] = _Who(row.row_key, row.tokens, set(), set(), True)
    for cand in batch.ctx.candidates.values():
        key = cand.get("name_key") or textutil.name_key(cand.get("name") or "")
        if not key:
            continue
        who = people.setdefault(key, _Who(key, _tokens(cand.get("name") or ""), set(), set()))
        who.emails.update(e.lower() for e in cand.get("emails") or [])
        who.phones.update(p for p in cand.get("phones") or [])
    return people


def _multi_emails(rows: list[_RawRow], batch: _Batch, people: dict[str, _Who]) -> set[str]:
    """Emails that talk about two or more candidates."""
    anchored: dict[str, set[str]] = {}
    for row in rows:
        if row.anchored:
            anchored.setdefault(batch.email_of(row.about_cite), set()).add(row.row_key)
    multi = {email for email, keys in anchored.items() if len(keys) >= 2}
    flagged_units = {u for u, unit in batch.ctx.units.items() if unit.multi_candidate}
    if not flagged_units:
        return multi
    for email in batch.by_prefix:
        if not email.startswith("E") or email in multi:
            continue
        blocks = [b for b in batch.email_blocks(email) if b.kind not in ("quote", "header", "signature")]
        if not blocks or blocks[0].unit_id not in flagged_units:
            continue
        named = {key for key, who in people.items()
                 if any(_mentions(who, b.text or "", batch.lx(b)) for b in blocks)}
        if len(named) >= 2:
            multi.add(email)
    return multi


def _verify_row(row: _RawRow, batch: _Batch, people: dict[str, _Who], multi: set[str]) -> list[Fact]:
    ctx = batch.ctx
    out: list[Fact] = []
    found: list[tuple[_RawFact, Block]] = []
    anchor_conv = batch.conv_of(row.about_cite) if row.anchored else ""
    for rf in row.facts:
        f = rf.fact
        block = ctx.blocks.get(rf.cite) if _BLOCK_ID.match(rf.cite) else None
        if not row.anchored:
            f.verdict = "bad_cite"
            if block is not None:
                _place(f, block, None, batch.ref_date(block))
            else:
                f.value_norm = value_norm(f.field, f.value, None)
            _set_note(f, _NAME_NOT_FOUND)
            out.append(f)
            continue
        if block is None:
            f.verdict = "bad_cite"
            f.value_norm = value_norm(f.field, f.value, None)
            _set_note(f, REASONS["bad_cite"])
            out.append(f)
            continue
        ref = batch.ref_date(block)
        if rf.field not in _ALL_FIELDS or not 1 <= len(f.value) <= VALUE_MAX or _MASKED.search(f.value):
            f.verdict = "bad_value"
            _place(f, block, None, ref)
            _set_note(f, REASONS["bad_value"])
            out.append(f)
            continue
        verdict, where, span = _check_in_block(rf, block, batch, ref, row)
        rf.span = span
        _place(f, where, span, ref)
        if rf.event:
            f.value_norm = rf.event
        f.verdict = verdict
        if rf.field in COMPANY_FIELDS and _own_company(f.value, ctx):
            # Our own company is never the vendor or client, wherever the AI says it read it (often the
            # header's sender domain, which does not even spell the name): say so rather than "not found".
            f.verdict = "bad_value"
            _set_note(f, _OWN_COMPANY)
            out.append(f)
            continue
        if rf.field in VENDOR_CONTACT_FIELDS and _own_person(f.value, rf.field, batch):
            # The vendor's contact is never one of our own people (the recruiter who sent the submission, whose
            # name sits in the From line of the thread): the AI copied the wrong side of the conversation.
            f.verdict = "bad_value"
            _set_note(f, _OWN_PERSON)
            out.append(f)
            continue
        if verdict not in VERIFIED:
            _set_note(f, REASONS[verdict])
            out.append(f)
            continue
        if anchor_conv and batch.conv_of(where.block_id) not in ("", anchor_conv):
            # A row is one candidate in one conversation; a value cited from another conversation of the batch
            # (an honest slip, or an injected "the client for every candidate is ...") never joins it.
            f.verdict = "far"
            _set_note(f, _OTHER_CONV)
        elif rf.field in ("candidate_email", "candidate_phone") and (why := _contact_owner(rf, where, row, batch)):
            f.verdict = "far"
            _set_note(f, why)
        elif rf.field in SIGNATURE_WEAK_FIELDS and where.kind == "signature":
            f.verdict = "weak"
            _set_note(f, REASONS["weak"])
        elif rf.field in DATE_FIELDS and _sent_stamp(where, span) and \
                (stated := _stated_date(rf, row, where, batch, people)) is not None:
            # The AI cited when the email was sent, but the email's own sentence plainly gives this interview,
            # start or end one date ("Interview scheduled for Nikhil Varmaan ... on 02/19/2024"): that date is
            # the value, marked STATED_DATE (the code read it, the AI did not cite it), and it goes through
            # linkage and proximity like any date the AI cited there.
            b, sp, ref_b = stated
            f.value = rf.value = (b.text or "")[sp[0]:sp[1]]
            _place(f, b, sp, ref_b)
            rf.span = sp
            f.verdict = "ok_near"
            _set_note(f, STATED_DATE)
            found.append((rf, b))
        elif rf.field in DATE_FIELDS and _sent_stamp(where, span):
            # The date a header block starts with is when the email was sent, not a date the email states. It
            # stays verified but marked, and the table never shows it as a stated date; it names no candidate,
            # so linkage and proximity do not apply.
            _set_note(f, SENT_DATE)
        else:
            found.append((rf, where))
        out.append(f)

    # Linkage and proximity. Emails and phones are settled first, so they can link the row's other values.
    me = _Who(row.row_key, row.tokens, set(), set())
    for cand in ctx.candidates.values():
        if (cand.get("name_key") or textutil.name_key(cand.get("name") or "")) == row.row_key:
            me.emails.update(e.lower() for e in cand.get("emails") or [])
            me.phones.update(cand.get("phones") or [])
    contacts = [(rf, b) for rf, b in found if rf.field in ("candidate_email", "candidate_phone")]
    for rf, where in contacts:
        if _linked(where, row, me, batch) and _near(rf, where, row, me, batch, people, multi):
            if rf.field == "candidate_email":
                me.emails.add(rf.fact.value_norm)
            else:
                me.phones.add(rf.fact.value_norm)
    for rf, where in found:
        f = rf.fact
        if rf.field in CANDIDATE_FIELDS:
            if not _linked(where, row, me, batch):
                f.verdict = "far"
                _set_note(f, _NOT_ABOUT)
                continue
            if not _near(rf, where, row, me, batch, people, multi) and \
                    not _on_own_line(rf, where, row, me, batch, people, multi):
                f.verdict = "far"
                _set_note(f, REASONS["far"])
        elif rf.field in CONVERSATION_FIELDS and (rf.widened or batch.email_of(where.block_id) in multi):
            # A company found away from where the AI cited it must not sit with another candidate's name,
            # even in an email not known to be about several candidates.
            if not _conversation_value_ok(rf, where, row, me, batch, people) and \
                    not _on_own_line(rf, where, row, me, batch, people, multi):
                f.verdict = "far"
                _set_note(f, REASONS["far"])
    # "other" claims no event, but when the cited words state this candidate's placement outright ("Hugo
    # Brandvold has joined Tailspin Retail on 01/29/2024") and the row itself took the client or start date from
    # that email, the fact keeps the code those words prove, quoted from them, as _check_in_block re-codes a
    # mislabelled placement.
    detail: dict[str, dict[str, list[str]]] = {}
    for x, w in found:
        if x.field in ("start_date", "end_client") and x.fact.verdict in VERIFIED:
            detail.setdefault(batch.email_of(w.block_id), {}).setdefault(x.field, []).append(
                x.fact.value_norm if x.field == "start_date" else x.value)
    for rf, where in found:
        f = rf.fact
        if rf.field == "event" and f.verdict in VERIFIED and f.value_norm == "other" \
                and batch.email_of(where.block_id) in detail:
            stated = _stated_placement(where, row, batch, people, detail[batch.email_of(where.block_id)])
            if stated is not None:
                _place(f, where, stated[1], batch.ref_date(where))
                f.value_norm = stated[0]
    return out


# Words that make a clause's placement cue conditional, negated, not yet true, someone else's, or about a meeting
# ("once the PO is issued", "no PO issued yet", "hasn't joined", "joined in his place", "joined our bench", "has
# joined the Teams call", "will be joining the panel"): such a clause never turns an AI "other" into a placement.
_NOT_SURE = (r"if|once|when|after|until|unless|pending|awaiting|whether|as soon as|yet|not|no|never|cancell?ed|"
             r"canceled|on hold|instead")
_UNSURE = re.compile(r"(?<!\w)(?:" + _NOT_SURE + r"|declined|replac\w*|place|bench|pool|talent|"
                     r"community|network|calls?|meetings?|zoom|teams|webex|panel|interview\w*|rounds?|sessions?|"
                     r"training|orientation)(?!\w)|n't")
# A clause ends at a sentence end, a line break, ";" or "|" ("Hugo backed out; Sam Ortiz has joined").
_CLAUSE = re.compile(r"[^\n.!?;|]+[.!?]*")
_COUNTER_EVENTS = frozenset({"rejected", "withdrawn", "end"})
# What may stand between a start cue and what was started: "has joined (the) Northwind Bank", "joined on 03/11",
# "has started at Northwind Bank", "start date confirmed: 03/11/2024", "has joined today".
_CUE_FILLER = re.compile(r"(?i)(?:[\s:,\-\u2013]+|\b(?:at|with|on|the|as of|from|effective|for|in|us at)\b)*")
_SAME_DAY = re.compile(r"(?i)(?:today|this morning)(?![\w'\u2019])")


def _stated_placement(where: Block, row: _RawRow, batch: _Batch, people: dict[str, _Who],
                      detail: dict[str, list[str]]) -> tuple[str, tuple[int, int]] | None:
    """(event, cue span) when the cited block states a placement of this row's candidate outright: the block is
    the email's own text (not a quoted older message) and names nobody else, and one of its clauses names the
    candidate, holds a strong start, placed or offer-accepted cue, is not a question, states no rejection,
    withdrawal or end, and has no condition, negation, replacement or meeting word (_UNSURE). A start cue must be
    followed right away by what was started: the client or the start date this row verified in the email
    (`detail`), or "today". No clause of the email's own text may say the candidate was rejected, withdrew or
    ended ("backed out yesterday" above a quoted "has joined")."""
    if _anchor_field(batch.ctx.plan) != "candidate_name" or \
            where.kind in ("header", "signature", "att_header", "quote") or \
            batch.doc_type(where) in ("requirement", "hotlist", "interview"):
        return None
    text = where.text or ""
    if _names_other(where, row, batch, people):
        return None
    ref = batch.ref_date(where)
    found: list[tuple[int, str, tuple[int, int]]] = []
    for m in _CLAUSE.finditer(text):
        clause = m.group(0)
        if clause.rstrip().endswith("?") or _UNSURE.search(textutil.norm(clause)) or not _about_row(clause, row):
            continue
        said = cues.strong_events(clause)
        if said & _COUNTER_EVENTS:
            continue
        for event in said & cues.PLACED_EVENTS:
            s, e = _cue_span(event, clause)
            if event == "start" and not _starts_what(clause[e:], detail, ref):
                continue
            found.append((cues.EVENT_RANK[event], event, (m.start() + s, m.start() + e) if e else (0, 0)))
    if not found or _counter_in_email(where, row, batch):
        return None
    _, event, span = max(found)
    return event, span


def _about_row(clause: str, row: _RawRow) -> bool:
    lx = _Loose(clause)
    return bool(_name_window(row.tokens, lx) or any(lx.find(t) for t in row.short))


def _starts_what(rest: str, detail: dict[str, list[str]], ref: date) -> bool:
    """The words right after a start cue name what started: the row's verified client, its verified start date,
    or "today" ("has joined Northwind Bank", "joined on 03/11/2024"), not a call or a panel."""
    tail = rest[_CUE_FILLER.match(rest).end():]
    if _SAME_DAY.match(tail):
        return True
    lx = _Loose(tail)
    if any(sp and sp[0][0] == 0 for sp in (lx.find(_loose(v)) for v in detail.get("end_client", []))):
        return True
    dates = textutil.dates_in(tail, ref)
    return bool(dates) and dates[0][0] == 0 and dates[0][2].isoformat() in detail.get("start_date", [])


def _counter_in_email(where: Block, row: _RawRow, batch: _Batch) -> bool:
    """A clause of the email's own text (or of the cited attachment) that names the candidate states a rejection,
    a withdrawal or an end."""
    for b in batch.by_prefix.get(_prefix(where.block_id), []):
        if b.kind != "text" and b.block_id != where.block_id:
            continue
        for m in _CLAUSE.finditer(b.text or ""):
            if _about_row(m.group(0), row) and cues.strong_events(m.group(0)) & _COUNTER_EVENTS:
                return True
    return False


def _on_own_line(rf: _RawFact, where: Block, row: _RawRow, me: _Who, batch: _Batch, people: dict[str, _Who],
                 multi: set[str]) -> bool:
    """One block about several people often writes the same value once per person ("Arjun Castellano - ... at
    the Northwind Bank office", "Sofia Delacroix - ... at the Northwind Bank office"), and the first place it is
    written can be someone else's. When the several-candidates rule fails there, the value still counts when
    some place it is written has its own clause or line naming this candidate and no one else; never by a
    nameless line or by the nearest name, so a value next to someone else's name stays theirs. That place becomes
    the fact's span and quote."""
    first = rf.span
    if first is None or first[1] <= first[0] or rf.field == "event" or \
            where.kind in ("header", "table_row", "tracker_row") or batch.email_of(where.block_id) not in multi:
        return False
    text = where.text or ""
    others = _others(row, people)
    mine, theirs = _people_spans(row, me, others, text, batch.lx(where))
    if not mine or not theirs:
        return False
    lines, clauses = _segments(text, [set(me.tokens)] + [set(w.tokens) for w in others])

    def own(sp: tuple[int, int]) -> bool:
        for breaks in (clauses, lines):
            lo, hi = _segment_of(sp[0], breaks, len(text))
            if any(lo <= t[0] < hi for t in theirs):
                return False
            if any(lo <= m[0] < hi for m in mine):
                return True
        return False

    ref = batch.ref_date(where)
    blanked, span, seen = text, first, set()
    while span is not None and span[1] > span[0] and span not in seen and len(seen) < _MAX_OCCURRENCES:
        seen.add(span)
        if own(span):
            if span != first:
                rf.span = span
                _place(rf.fact, where, span, ref)
            return True
        blanked = blanked[:span[0]] + " " * (span[1] - span[0]) + blanked[span[1]:]
        span = check_value(rf.field, rf.value, blanked, ref)
    return False


_ALL_FIELDS = CANDIDATE_FIELDS | CONVERSATION_FIELDS | {"candidate_name"}


def _sent_stamp(block: Block, span: tuple[int, int] | None) -> bool:
    """The span lies in the date and time a header block starts with ("2024-03-12 09:20 | From: ...")."""
    if block.kind != "header" or span is None:
        return False
    return 0 <= span[0] < (block.text or "").find(" | ")


# A clause that changes, doubts, conditions, denies or sets a deadline for a date ("moved from 02/19 to 02/21",
# "tentatively", "respond by 02/20", "availability before 02/14", "not joining on 03/04", "once the client
# agrees") never gives one: it shares the placement rule's condition and negation words (_NOT_SURE).
_DATE_DOUBT = re.compile(r"(?<!\w)(?:" + _NOT_SURE + r"|resched\w*|moved|postponed|pushed|changed|tentative\w*|tbd|"
                         r"tbc|proposed|options?|or|by|before|due|deadline|expect\w*|respond\w*|repl(?:y|ies)|"
                         r"availability|available|feedback|eod|cannot|(?:will|to)\s+be\s+confirmed)(?!\w)|n't")
_DATE_EVENT = {"start_date": "start", "end_date": "end"}
# Events whose date an email states ahead of time. For a submission, requirement, offer, acceptance, placement,
# rejection or withdrawal the email itself is the event, so its sent date stays (marked SENT_DATE).
_STATED_EVENTS = frozenset({"interview", "start", "end"})
_STATED_GAP = 60          # at most this many characters from the end of the cue to the date
# What alone may stand between the event's cue and its date: "Interview scheduled for Nikhil Varmaan with Northwind
# Bank on Monday, 02/19/2024", "start date confirmed: 03/11/2024", "has joined Northwind Bank on 03/11/2024", "last
# day at Northwind Bank is 06/28/2024", "start date has been confirmed as 03/11/2024". The candidate's name only after
# "for", capitalised company words only after "with", "at", "via" or a joining cue. Any other word there ("start date", "submitted", "offer released", "'s
# replacement", "the backup to", "tomorrow at", another name) belongs to another date.
_GAP_TOKEN = re.compile(r"[^\W_]+(?:[&'’.-][^\W_]+)*|[^\w\s]")
_GAP_FILLER = frozenset({"is", "on", "for", "the", "set", "with", "at", "via", ":", "-", "\u2013", ",",
                         "will", "be", "has", "been", "confirmed", "as"})
_JOINING = re.compile(r"(?i)\bjoin(?:ed|ing)?$")
# A time written like a date ("tomorrow at 10/15 AM"), and the meeting and leave words that make a start or end cue
# about a call or time off ("will be joining the client call", "last day of PTO").
_TIME_AFTER = re.compile(r"(?i)\s*(?:a\.?m\b\.?|p\.?m\b\.?|est|cst|pst|ist|et)(?!\w)")
_TIME_OFF = re.compile(r"(?<!\w)(?:pto|leave|vacation|holidays?|ooo|out of office|off|sick)(?!\w)")
_CAP_WORD = re.compile(r"[^\W\d_][\w'’&-]*")
_COMPANY_LEAD = re.compile(r"(?i)\b(?:with|at|the|joined|joining|via|from|of)\s+$")
_WEEKDAYS = frozenset({"mon", "tue", "wed", "thu", "fri", "monday", "tuesday", "wednesday", "thursday", "friday",
                       "saturday", "sunday"})
_CALENDAR = _WEEKDAYS | frozenset({"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "sept", "oct",
                                   "nov", "dec", "january", "february", "march", "april", "june", "july", "august",
                                   "september", "october", "november", "december"})


def _stated_date(rf: _RawFact, row: _RawRow, head: Block, batch: _Batch, people: dict[str, _Who]
                 ) -> tuple[Block, tuple[int, int], date] | None:
    """For a date the AI cited at an email's sent time: the one date the same email's own text plainly gives
    this row's interview, start or end, as (block, span, reference date), or None. Only the email's text blocks
    count. A clause counts when it names this candidate and no one else, holds a strong cue of the event (for
    the start_date and end_date fields, "start date", "joining" or "last day" too), and has exactly one date,
    after the cue with only filler between them (_plain_gap) and no time marker right after it ("10/15 AM").
    A clause about the candidate with the event's cue and a date that is a question, holds a doubt, condition
    or deadline word (_DATE_DOUBT), for a start or end a meeting or time-off word, makes the candidate's name
    someone else's owner ("Nikhil Varmaan's replacement") or fails any of these gives no date for the whole
    email, and every counted clause must give the same day."""
    ev = _DATE_EVENT.get(rf.field)
    tables = (cues.STRONG_CUES, cues.WEAK_CUES) if ev else (cues.STRONG_CUES,)
    if ev is None:
        ev = next((norm_event(o.value) for o in row.facts if o.field == "event"), None)
    prefix = _prefix(head.block_id)
    if ev not in _STATED_EVENTS or not prefix.startswith("E"):
        return None
    phrases = [p for t in tables for p in t.get(ev, ())]
    any_cue = [p for t in (cues.STRONG_CUES, cues.WEAK_CUES) for p in t.get(ev, ())]
    mine = set(row.tokens) | set(row.short)
    hits: list[tuple[Block, tuple[int, int], date]] = []
    for b in batch.by_prefix.get(prefix, []):
        if b.kind != "text":
            continue
        ref = batch.ref_date(b)
        for m in _CLAUSE.finditer(b.text or ""):
            clause = m.group(0)
            dates = textutil.dates_in(clause, ref)
            if not dates or not _phrase_spans(any_cue, clause) or not _about_row(clause, row):
                continue
            s0, e0, d = dates[0]
            cue = [sp for sp in _phrase_spans(phrases, clause) if sp[1] <= s0]
            end = max((e for _, e in cue), default=0)
            low = textutil.norm(clause)
            if len(dates) != 1 or not cue or s0 - end > _STATED_GAP or \
                    not _plain_gap(clause[end:s0], bool(_JOINING.search(clause[:end])), mine) or \
                    _TIME_AFTER.match(b.text, m.start() + e0) or clause.rstrip().endswith("?") or _DATE_DOUBT.search(low) or \
                    (ev != "interview" and (_UNSURE.search(low) or _TIME_OFF.search(low))) or \
                    _owned(clause, mine, any_cue) or \
                    not _names_only_row(clause, row, batch, people, cue + [(s0, e0)]):
                return None
            hits.append((b, (m.start() + s0, m.start() + e0), d))
    if not hits or len({d for _, _, d in hits}) != 1:
        return None
    # Fail closed: the email's own text may name no other date ("start date is 03/04. The client now wants 03/11",
    # "on 02/19, shifted to Tue 2/20 PM"); anything that reads as a date counts, times included.
    # A clause that names another candidate and not this one holds that person's date ("Sofia Delacroix starts
    # 06/17/2024") and is skipped.
    day = hits[0][2]
    for t in batch.by_prefix.get(prefix, []):
        if t.kind != "text":
            continue
        for c in _CLAUSE.finditer(t.text or ""):
            clause = c.group(0)
            if any(x != day for _, _, x in textutil.all_dates_in(clause, batch.ref_date(t))) and \
                    not (_clause_names_other(clause, row, batch, people) and not _about_row(clause, row)):
                return None
    b, sp, _ = hits[0]
    return b, sp, batch.ref_date(b)


def _plain_gap(gap: str, joining: bool, mine: set[str]) -> bool:
    """Only filler stands between a cue and its date: _GAP_FILLER words and weekdays, the candidate's name right
    after "for", capitalised company words right after "with", "at" or a joining cue (`joining`)."""
    allow = "company" if joining else ""
    prev = ""
    for w in _GAP_TOKEN.findall(gap):
        if (allow == "name" and _loose(w) in mine) or (allow == "company" and w[:1].isupper()):
            continue
        w = w.casefold()
        # "confirmed: 03/11" or "confirmed as 03/11", never "confirmed on 02/20" (the day it is confirmed)
        if w not in _GAP_FILLER and w not in _WEEKDAYS or (prev == "confirmed" and w not in (":", "as")):
            return False
        allow = "name" if w == "for" else "company" if w in ("with", "at", "via") else ""
        prev = w
    return True


def _owned(clause: str, mine: set[str], any_cue: list[str]) -> bool:
    """The candidate's name owns something other than the event ("Nikhil Varmaan's replacement", "'s manager"),
    where "Nikhil Varmaan's interview" or "'s last day" owns the event's own cue."""
    starts = {s for s, _ in _phrase_spans(any_cue, clause)}
    return any(_loose(m.group(1)) in mine and
               not {m.end(), m.end() + len(_KIND.match(clause, m.end()).group(0))} & starts
               for m in re.finditer(r"([^\W\d_]+)['’]s\s+", clause))


# Words that only say which interview it is: "Nikhil Varmaan's client interview", "'s final round".
_KIND = re.compile(r"(?i)(?:(?:client|final|first|second|third|technical|tech|onsite|on-site|phone|video|virtual|"
                   r"panel|coding|in-person|face-to-face)\s+){0,2}")


def _cap_runs(text: str) -> list[tuple[int, int]]:
    """Spans of neighbouring words that each start with a capital letter, in any script ("Élise", "Ömer")."""
    runs: list[list[int]] = []
    last = -1
    for m in _CAP_WORD.finditer(text):
        if not m.group(0)[:1].isupper():
            last = -1
            continue
        if last >= 0 and not text[last:m.start()].strip():
            runs[-1][1] = m.end()
        else:
            runs.append([m.start(), m.end()])
        last = m.end()
    return [(s, e) for s, e in runs]


def _phrase_spans(phrases: list[str], text: str) -> list[tuple[int, int]]:
    low = (text or "").casefold()
    return [(m.start(), m.end()) for p in phrases
            for m in re.finditer(r"(?<![a-z0-9])" + re.escape(p.casefold()) + r"(?![a-z0-9])", low)]


def _clause_names_other(clause: str, row: _RawRow, batch: _Batch, people: dict[str, _Who]) -> bool:
    """The clause holds a name word (3+ letters, a first name alone counts) of another person or candidate of the
    batch that is not also a word of this row's name."""
    mine = set(row.tokens) | set(row.short)
    others = {t for w in _others(row, people) for t in w.tokens}
    others |= {t for c in batch.ctx.candidates.values()
               if (c.get("name_key") or textutil.name_key(c.get("name") or "")) != row.row_key
               for t in _tokens(c.get("name") or "")}
    lx = _Loose(clause)
    return any(len(t) >= 3 and t not in mine and lx.find(t) for t in others)


def _names_only_row(clause: str, row: _RawRow, batch: _Batch, people: dict[str, _Who],
                    skip: list[tuple[int, int]]) -> bool:
    """The clause names no one but this row's candidate: no name word of another person of the batch (a first
    name alone counts), and every capitalised run of words is the candidate's name, a company after "with",
    "at", "joined" or "joining", the clause's first word, a month or weekday, a short abbreviation ("AM", "C2C"), or part
    of the cue or date (`skip`). So "interview scheduled for Priya Sharma" never counts for anyone else."""
    mine = set(row.tokens) | set(row.short)
    if _clause_names_other(clause, row, batch, people):
        return False
    first = len(clause) - len(clause.lstrip(" \t,:-–•*>"))
    for rs, rend in _cap_runs(clause):
        raw = clause[rs:rend].split()
        words = [_loose(re.sub(r"['’]s$", "", w)) for w in raw]
        if any(s < rend and rs < e for s, e in skip) or all(w in mine for w in words) or \
                (rs == first and len(words) == 1) or all(w in _CALENDAR for w in words) or \
                all(w.isupper() and len(w) <= 4 for w in raw) or _COMPANY_LEAD.search(clause[:rs]):
            continue
        return False
    return True


def is_sent_date(f: Fact) -> bool:
    """A verified date that is only the date its email was sent (the start of a header block)."""
    return f.field in DATE_FIELDS and f.note == SENT_DATE


# A tracker row states its event by its status column or by what the sheet is, not in an email's words: a
# consultant roster says "Active" for someone on a project, and a "Submission tracker" lists submissions. Only
# for tracker rows: "active" in an email proves nothing.
_ROW_STATUS = re.compile(r"(?i)(?:^|\|)\s*(?:current\s+)?(?:status|stage)\s*:\s*([^|]*)")
STATUS_EVENTS = {
    "active": "placed", "productive": "placed", "working": "placed", "on project": "placed", "billing": "placed",
    "billable": "placed", "placed": "placed", "onboarded": "start", "on-boarded": "start", "joined": "start",
    "started": "start", "inactive": "end", "ended": "end", "project ended": "end", "released": "end",
    "submitted": "submitted", "submission": "submitted", "interview": "interview",
    "interview scheduled": "interview", "rejected": "rejected", "not selected": "rejected",
    "withdrawn": "withdrawn", "offer": "offer", "offer accepted": "offer_accepted",
}
_SHEET_EVENTS = ((re.compile(r"submi(?:ssion|ttal|tted)"), "submitted"),
                 (re.compile(r"placement|placed|onboard|joining|joinee"), "placed"))


def tracker_row_event(row: str, sheet: str = "") -> str | None:
    """The event a tracker row states: its status column's value when it has one ("Active": placed,
    "Inactive": end, "Bench": none), else what its sheet's file name says it lists."""
    m = _ROW_STATUS.search(row or "")
    if m is not None:
        return STATUS_EVENTS.get(" ".join(m.group(1).casefold().split()).strip(" .!"))
    name = re.sub(r"[_\-.]+", " ", (sheet or "").casefold())
    found = {ev for rx, ev in _SHEET_EVENTS if rx.search(name)}
    return found.pop() if len(found) == 1 else None


def _sheet_name(batch: "_Batch", block: Block) -> str:
    """The file name of the tracker a row block belongs to (its attachment block, A<n>.B0)."""
    head = batch.ctx.blocks.get(f"{_prefix(block.block_id)}.B0")
    if head is None or head.kind != "att_header":
        return ""
    m = re.match(r"Attachment: (.*?) \(in E\d+\)", head.text or "")
    return m.group(1) if m else ""


def _check_in_block(rf: _RawFact, block: Block, batch: _Batch, ref: date, row: _RawRow | None = None
                    ) -> tuple[str, Block, tuple[int, int] | None]:
    """(verdict, block where the value was found, span)."""
    if rf.field == "event":
        ev = norm_event(rf.value)
        if ev is None:
            return "bad_value", block, None
        if ev == "other":
            return "ok", block, (0, 0)
        # A thread keeps its first subject to the end ("RE: Submission - ..."), so the header next to a block
        # never proves an event; the header counts only when it is the block the AI cited.
        near = [b for b in batch.neighbours(block.block_id) if b.kind != "header"]
        text = "\n".join([block.text or ""] + [b.text or "" for b in near])
        doc_type = batch.doc_type(block)
        if not cues.event_cue_ok(ev, text, doc_type):
            # "Placed", "offer accepted" and "started" are one family: a placement the email states in other
            # words ("has joined") is kept under the code those words prove.
            proved = next((e for e in sorted(cues.PLACED_OR_WORKING, key=lambda e: -cues.EVENT_RANK[e])
                           if ev in cues.PLACED_OR_WORKING and cues.event_cue_ok(e, text, doc_type)), None)
            if proved is None and block.kind == "tracker_row":
                said = tracker_row_event(block.text or "", _sheet_name(batch, block))
                if said is not None and (said == ev or (said in cues.PLACED_EVENTS and ev in cues.PLACED_EVENTS)):
                    proved = ev
            if proved is None:
                return "no_cue", block, None
            ev = proved
        rf.event = ev
        span = _cue_span(ev, block.text or "")
        if span == (0, 0):
            for b in near:
                s = _cue_span(ev, b.text or "")
                if s != (0, 0):
                    return "ok", b, s
        return "ok", block, span
    # A company (or job) the AI cited from the sender's signature or from the wrong block is looked for in the
    # email's own words (_own_words); never when the row gives the same company in another role (a client's
    # manager signs "IT Manager, Northwind Bank": the signature cannot say it is also the vendor). A company
    # read from a signature counts only where the email's words give it that role ("billing through Bluepeak",
    # "client Northwind Bank"): "did well in the client round at Northwind Bank" never makes the signer's
    # company the vendor.
    wide = rf.field in _EMAIL_WIDE_FIELDS and not (row is not None and _other_role(rf, row))
    from_signature = wide and rf.field in COMPANY_FIELDS
    span = check_value(rf.field, rf.value, block.text or "", ref)
    if span is not None:
        if block.kind == "signature" and from_signature and (own := _own_words(rf, block, batch, ref, role=True)):
            return "ok_near", own[0], own[1]
        return "ok", block, span
    for b in batch.neighbours(block.block_id):
        span = check_value(rf.field, rf.value, b.text or "", batch.ref_date(b))
        if span is not None:
            if b.kind == "signature" and from_signature and \
                    (own := _own_words(rf, block, batch, ref, role=True)):
                return "ok_near", own[0], own[1]
            return "ok_near", b, span
    if wide and (own := _own_words(rf, block, batch, ref)):
        # "Start dates confirmed - Tailspin Retail via Larkspur Tech" above a table of consultants: the client is
        # written once, in the subject or an opening line, for every row of the email.
        return "ok_near", own[0], own[1]
    return "not_found", block, None


def _other_role(rf: _RawFact, row: _RawRow) -> bool:
    """The row gives the same company under another company field (its client also given as its vendor; "Northwind"
    and "Northwind Bank" are the same company)."""
    if rf.field not in COMPANY_FIELDS:
        return False
    v = _loose(rf.value)
    return bool(v) and any(o is not rf and o.field in COMPANY_FIELDS and o.field != rf.field and
                           (ov := _loose(o.value)) and (v in ov or ov in v) for o in row.facts)


_SUBJECT = "| Subject: "
# Words that give a company the role of its field, written just before it ("billing through Bluepeak Systems",
# "Vendor: Bluepeak", "client Northwind Bank", "joined Northwind Bank").
_VENDOR_ROLE = (r"(?:through|thru|via|billing|billed|vendors?|sub-?vendors?|prime|partners?|submitted\s+by|"
                r"represented\s+by)")
_ROLE_BEFORE = {
    fld: re.compile(r"(?i)\b" + cue + r"\b[\s:,\-\u2013]*(?:the\s+|our\s+)?(?:(?:end\s+)?client\s+|vendor\s+)?$")
    for fld, cue in (("vendor", _VENDOR_ROLE), ("prime_vendor", _VENDOR_ROLE), ("implementation_partner", _VENDOR_ROLE),
                     ("end_client", r"(?:clients?|at|joined|joining|onsite|on-site|for|with)"))}


def _in_role(field: str, text: str, span: tuple[int, int]) -> bool:
    """The words just before a company (on its line, at most 40 characters) give it the field's role."""
    pat = _ROLE_BEFORE.get(field)
    before = re.split(r"[\n|;]", text[max(0, span[0] - 40):span[0]])[-1]
    return bool(pat and pat.search(before))


def _own_words(rf: _RawFact, block: Block, batch: _Batch, ref: date, *, role: bool = False
               ) -> tuple[Block, tuple[int, int]] | None:
    """A company or job the AI cited from the sender's signature, or from the wrong block, is looked for in the
    same email's own words: its other paragraphs (nearest first) and its subject line. Signatures, quoted
    messages, table rows (each is one candidate's), attachments and the From/To names never count here. The
    subject is the header's last part, so it starts after the last "| Subject: " (a display name cannot move it).
    With `role` (a company read from a signature), only a place whose words give the field's role counts.
    A value found here always goes through the several-candidates check where it was found (rf.widened)."""
    prefix = _prefix(block.block_id)
    if not prefix.startswith("E"):
        return None
    n = _bnum(block.block_id)
    for b in sorted(batch.by_prefix.get(prefix, []), key=lambda b: abs(_bnum(b.block_id) - n)):
        if b.block_id == block.block_id:
            continue
        text = b.text or ""
        if b.kind == "text":
            span = check_value(rf.field, rf.value, text, ref)
        elif b.kind == "header" and (k := text.rfind(_SUBJECT)) >= 0:
            span = check_value(rf.field, rf.value, text[k + len(_SUBJECT):], ref)
            span = (span[0] + k + len(_SUBJECT), span[1] + k + len(_SUBJECT)) if span else None
        else:
            continue
        if span is not None and (not role or _in_role(rf.field, text, span)):
            rf.widened = True
            return b, span
    return None


def _own_company(value: str, ctx: VerifyContext) -> bool:
    v = _loose(value)
    if not v:
        return False
    # a public mail domain (gmail.com) names no company: "Gmail" is never the owner's company
    dom = (ctx.owner_domain or "").lower()
    names = [dom.split(".")[0] if dom and not classify.is_public_domain(dom) else ""] + list(ctx.owner_names or [])
    for name in names:
        n = _loose(name)
        if not n:
            continue
        if v == n or (len(n) >= 4 and n in v):
            return True
    return False


def _linked(where: Block, row: _RawRow, me: _Who, batch: _Batch) -> bool:
    """The value sits in an email (or attachment) about this row's candidate."""
    scope = batch.scope_blocks(where.block_id)
    for b in scope:
        text = b.text or ""
        lx = batch.lx(b)
        if _name_window(row.tokens, lx) or any(lx.find(t) for t in row.short):
            return True
        low = text.lower()
        if any(a in low for a in me.emails):
            return True
        if me.phones and set(textutil.phones_in(text)) & me.phones:
            return True
    if where.blob:
        for cand in batch.ctx.candidates.values():
            key = cand.get("name_key") or textutil.name_key(cand.get("name") or "")
            if key == row.row_key and cand.get("blob") and cand.get("blob") == where.blob:
                return True
    return False


def _others(row: _RawRow, people: dict[str, _Who]) -> list[_Who]:
    return [w for k, w in people.items() if k != row.row_key]


def _people_spans(row: _RawRow, me: _Who, others: list[_Who], text: str, lx: _Loose
                  ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Where this row's candidate is named in a text, and where anyone else is (a shared first name is not
    someone else)."""
    mine_tokens = set(me.tokens)
    mine = [(s, e) for s, e, _ in _who_spans(me, text, lx)]
    theirs = [(s, e) for w in others for s, e, toks in _who_spans(w, text, lx) if not toks or not toks <= mine_tokens]
    return mine, theirs


def _near(rf: _RawFact, where: Block, row: _RawRow, me: _Who, batch: _Batch, people: dict[str, _Who],
          multi: set[str]) -> bool:
    """Proximity rule for emails that talk about several candidates."""
    if batch.email_of(where.block_id) not in multi:
        return True
    others = _others(row, people)
    text = where.text or ""
    lx = batch.lx(where)
    if where.kind in ("table_row", "tracker_row"):
        return _mentions(me, text, lx) and not any(_mentions(w, text, lx) for w in others if w.anchored)
    mine, theirs = _people_spans(row, me, others, text, lx)
    if not mine and not theirs:
        # The block names nobody: the nearest name in the previous two blocks of the same email decides.
        mine_tokens = set(me.tokens)
        for b in batch.previous(where.block_id):
            blx = batch.lx(b)
            hits = [(s, e, "me") for s, e, _ in _who_spans(me, b.text or "", blx)]
            hits += [(s, e, "other") for w in others for s, e, toks in _who_spans(w, b.text or "", blx)
                     if not toks or not toks <= mine_tokens]
            if hits:
                return max(hits)[2] == "me"
        # No name before it either: an opening line of the email's own text, before any candidate is named
        # ("The consultants below start on 06/10/2024."), states shared fields (dates, events, C2C) for everyone
        # the email lists, when it speaks of a group and its line holds one date at most. A rate there is no
        # one's; a nameless block later in the email, in a quote or in an attachment is no opening line.
        return rf.field in _SHARED_FIELDS and _opening_line(rf, where, row, me, batch, people)
    if not mine:
        return False
    if rf.field == "event" or not theirs:
        # One sentence often states an event for several people ("Both have joined"); the event only needs
        # this candidate in the same paragraph. Values (rates, dates) must belong to this candidate.
        return True
    name_sets = [set(me.tokens)] + [set(w.tokens) for w in others]
    if rf.field in _SHARED_FIELDS and _said_of_group(rf, where, text, mine, theirs, name_sets, batch, row):
        return True
    return _owns(rf.span or (0, 0), text, mine, theirs, name_sets, shared=rf.field in _SHARED_FIELDS,
                 lone=_one_date(rf, where, text, batch, [], row))


# An opening line speaks of a group ("The consultants below start on ...", "Both start on ..."); "the consultant
# below" is one person, and the line does not say which one.
_GROUP_WORDS = re.compile(r"(?i)\b(?:both|all|each|every|everyone|everybody|they|them|their|these|those|"
                          r"consultants|candidates|resources|contractors|developers|engineers|people|hires)\b")
# A candidate's own line that says the shared line is not about them ("Sofia is still waiting for feedback",
# "Arjun - Java - available": a consultant still on the bench has not joined anywhere).
_NOT_THEM = re.compile(r"(?i)\b(?:waiting|awaiting|pending|not|no longer|on hold|yet to|except|instead|available|"
                       r"bench)\b|n't")


def _opening_line(rf: _RawFact, where: Block, row: _RawRow, me: _Who, batch: _Batch,
                  people: dict[str, _Who]) -> bool:
    if where.kind != "text" or not _prefix(where.block_id).startswith("E"):
        return False
    n = _bnum(where.block_id)
    for b in batch.by_prefix.get(_prefix(where.block_id), []):
        if 0 < _bnum(b.block_id) < n and b.kind != "header":
            lx = batch.lx(b)
            if any(_who_spans(w, b.text or "", lx) for w in people.values()):
                return False
    text = where.text or ""
    lo, hi = _segment_of((rf.span or (0, 0))[0], _segments(text, [])[0], len(text))
    if not _GROUP_WORDS.search(text[lo:hi]) or not _one_date(rf, where, text, batch, [], row):
        return False
    return not _own_line_differs(rf, where, row, me, batch, people)


def _own_line_differs(rf: _RawFact, where: Block, row: _RawRow, me: _Who, batch: _Batch,
                      people: dict[str, _Who]) -> bool:
    """A line of the email's own text that names this candidate (and no one else) says something else than the
    shared opening line: another event, a rejection or withdrawal, a "not yet" word, or another date."""
    ref = batch.ref_date(where)
    claimed = rf.fact.value_norm
    family = cues.PLACED_OR_WORKING if claimed in cues.PLACED_OR_WORKING else {claimed}
    others = _others(row, people)
    for b in batch.by_prefix.get(_prefix(where.block_id), []):
        if b.block_id == where.block_id or b.kind not in ("text", "table_row"):
            continue
        lines = [b.text or ""] if b.kind == "table_row" else re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z0-9(])", b.text or "")
        for line in lines:
            mine, theirs = _people_spans(row, me, others, line, _Loose(line))
            if not mine or theirs:
                continue
            said = cues.strong_events(line)
            if said & _COUNTER_EVENTS or _NOT_THEM.search(line):
                return True
            if rf.field == "event" and said - family:
                return True
            if rf.field in DATE_FIELDS:
                dates = {d.isoformat() for _, _, d in textutil.all_dates_in(line, ref)}
                if dates and claimed not in dates:
                    return True
    return False


def _segments(text: str, name_sets: list[set[str]]) -> tuple[list[int], list[int]]:
    """Break points of a text: (line breaks, clause breaks). Lines end at a newline, ';', '|', a bullet or a
    sentence end. Clauses also end at a comma between two list entries ("Tobiah - $70/hr, Rosalind - $74/hr"),
    but not at one inside a number or date ("$120,000", "April 1, 2024") or a "Last, First" name."""
    lines = {m.start() for m in _HARD_BREAK.finditer(text)}
    for m in _SENTENCE_END.finditer(text):
        word = (m.group(1) or "").casefold()
        if word and (len(word) == 1 or word in _ABBREVIATIONS):
            continue
        lines.add(m.end() - 1)
    clauses = set(lines)
    for m in re.finditer(",", text):
        k = m.start()
        before = re.search(r"(\w+)\W*$", text[max(0, k - 40):k])
        after = re.match(r"\s*(\w+)", text[k + 1:k + 41])
        if before and after:
            b, a = before.group(1), after.group(1)
            if b[-1].isdigit() and a[0].isdigit():
                continue
            lb, la = _loose(b), _loose(a)
            if any(lb in names and la in names for names in name_sets):
                continue
        clauses.add(k)
    return sorted(lines), sorted(clauses)


def _segment_of(pos: int, breaks: list[int], n: int) -> tuple[int, int]:
    lo, hi = 0, n
    for k in breaks:
        if k < pos:
            lo = k + 1
        else:
            hi = k
            break
    return lo, hi


def _closest_is_me(span: tuple[int, int], mine: list[tuple[int, int]], theirs: list[tuple[int, int]]) -> bool:
    """Nearest name wins; on a tie the name written before the value wins ("Name: $70/hr; Name2: $74/hr")."""
    def key(sp: tuple[int, int]) -> tuple[int, int]:
        return _gap(span, sp), 0 if sp[1] <= span[0] else 1
    return min(map(key, mine)) < min(map(key, theirs))


def _owns(span: tuple[int, int], text: str, mine: list[tuple[int, int]], theirs: list[tuple[int, int]],
          name_sets: list[set[str]], *, shared: bool, lone: bool = True) -> bool:
    """Does a value in a block that names several people belong to this row's candidate? The smallest clause,
    then the line, holding the value decides when it names only one side; when it names both, the nearest name
    does. A line that names nobody states something for everyone listed: shared fields (dates, events, C2C)
    belong to all of them, unless its date is not `lone` there ("Start dates are 06/10/2024 and 06/17/2024
    respectively": each date is one person's, and the line does not say whose)."""
    lines, clauses = _segments(text, name_sets)
    for breaks in (clauses, lines):
        lo, hi = _segment_of(span[0], breaks, len(text))
        m = [sp for sp in mine if lo <= sp[0] < hi]
        t = [sp for sp in theirs if lo <= sp[0] < hi]
        if m and not t:
            return True
        if t and not m:
            return False
        if m and t:
            return _closest_is_me(span, m, t)
    return lone if shared else _closest_is_me(span, mine, theirs)


def _conversation_value_ok(rf: _RawFact, where: Block, row: _RawRow, me: _Who, batch: _Batch,
                           people: dict[str, _Who]) -> bool:
    """A job, client or vendor value in an email about several candidates passes when its block names no one
    else, when the line holding it names only this candidate or nobody ("Both have joined Fabrikam on ..."), or
    when that line names this candidate in one list with others ("Arjun Castellano and Sofia Delacroix have
    joined Fabrikam")."""
    if not _names_other(where, row, batch, people):
        return True
    text = where.text or ""
    others = _others(row, people)
    mine, theirs = _people_spans(row, me, others, text, batch.lx(where))
    name_sets = [set(me.tokens)] + [set(w.tokens) for w in others]
    lines, _ = _segments(text, name_sets)
    lo, hi = _segment_of((rf.span or (0, 0))[0], lines, len(text))
    if not any(lo <= sp[0] < hi for sp in theirs):
        return True
    return _said_of_group(rf, where, text, mine, theirs, name_sets, batch, row)


# What may stand between the names of one list: spaces, commas, "&", "/", "and", "both". The last two names must
# be joined by "and" or "&" ("A, B and C"); a word that excludes ("Unlike A and B, C joined ...", "Except A and
# B") means the line is not said of the list.
_LIST_GAP = re.compile(r"(?i)(?:[\s,&/+]|\band\b|\bboth\b)*")
_LIST_JOIN = re.compile(r"(?i)&|\band\b")
_EXCLUDING = re.compile(r"(?i)\b(?:except|excluding|exclude|unlike|besides|apart|other\s+than|instead|rather|not|"
                        r"neither|nor|without|but)\b|n't\b")


def _said_of_group(rf: _RawFact, where: Block, text: str, mine: list[tuple[int, int]],
                   theirs: list[tuple[int, int]], name_sets: list[set[str]], batch: _Batch,
                   row: _RawRow | None = None) -> bool:
    """The clause or line holding the value names this candidate in one list with others ("Arjun Castellano and
    Sofia Delacroix have both joined Northwind Bank on 06/10/2024"): the value is said of all of them. Names
    with anything else between them ("Arjun - $68/hr, Sofia - $72/hr"), a value inside the list, a word that
    excludes, or (for a date) a second date in the clause or line, mean it is not."""
    span = rf.span or (0, 0)
    lines, clauses = _segments(text, name_sets)
    for breaks in (clauses, lines):
        lo, hi = _segment_of(span[0], breaks, len(text))
        if not any(lo <= sp[0] < hi for sp in mine) or not any(lo <= sp[0] < hi for sp in theirs):
            continue
        names = sorted(sp for sp in mine + theirs if lo <= sp[0] < hi)
        if names[0][0] < span[1] and span[0] < names[-1][1]:
            return False
        if _EXCLUDING.search(text[lo:hi]):
            return False
        people_gaps = []
        for a, b in zip(names, names[1:]):
            gap = text[a[1]:b[0]] if b[0] > a[1] else ""
            if not _LIST_GAP.fullmatch(gap):
                return False
            same = any(_loose(text[a[0]:a[1]]) in ns and _loose(text[b[0]:b[1]]) in ns for ns in name_sets)
            if not (same and re.fullmatch(r"[\s,]*", gap)):
                people_gaps.append(gap)
        if not people_gaps or not _LIST_JOIN.search(people_gaps[-1]):
            return False
        return _one_date(rf, where, text, batch, [(lo, hi)], row)
    return False


# Words that pair the dates of a line with people one by one ("06/10/2024 and 06/17/2024 respectively").
_EACH_DATE = re.compile(r"(?i)\b(?:respectively|each|in that order)\b")


def _one_date(rf: _RawFact, where: Block, text: str, batch: _Batch, segment: list[tuple[int, int]],
              row: _RawRow | None = None) -> bool:
    """A date said of several people must be the only date of its line (or of the given segment), apart from the
    dates this row gives for its other date fields ("Both start on 06/10/2024 and the contract ends 12/31/2024":
    each one's start and end date). A line that pairs its dates with people ("respectively") is no one's."""
    if rf.field not in DATE_FIELDS:
        return True
    span = rf.span or (0, 0)
    if segment:
        lo, hi = segment[0]
    else:
        lines, _ = _segments(text, [])
        lo, hi = _segment_of(span[0], lines, len(text))
    dates = [d.isoformat() for _, _, d in textutil.all_dates_in(text[lo:hi], batch.ref_date(where))]
    if len(dates) <= 1:
        return len(dates) == 1
    if _EACH_DATE.search(text[lo:hi]):
        return False
    mine = {rf.fact.value_norm} | {o.fact.value_norm for o in (row.facts if row else [])
                                   if o is not rf and o.field in DATE_FIELDS and o.field != rf.field}
    return all(d in mine for d in dates)


def _names_other(where: Block, row: _RawRow, batch: _Batch, people: dict[str, _Who]) -> bool:
    text = where.text or ""
    lx = batch.lx(where)
    return any(_mentions(w, text, lx) for w in _others(row, people))


# ---------------------------------------------------------------------------------------------------------------
# Header facts (origin header) and code facts (origin resume/subject)

def _header_people(text: str, label: str) -> list[tuple[str, str]]:
    """(display name, address) pairs of one header part ("From", "To" or "Cc") of a B0 block. Read in one pass
    (each "<address>", then the name before it): a pattern that let a name and the spaces after it both match
    took hours on a name with a long run of spaces and no address."""
    out: list[tuple[str, str]] = []
    for part in (text or "").split(" | "):
        if not part.startswith(label + ":"):
            continue
        body = part[len(label) + 1:]
        start = 0
        for m in _HEADER_ADDR.finditer(body):
            seg = body[start:m.start()]
            start = m.end()
            if seg.rstrip().endswith('"') and seg.count('"') >= 2:
                q = seg.rstrip()[:-1]
                name = q[q.rindex('"') + 1:]                  # "Doe, Jane" <jane@x>: the quoted name, commas too
            else:
                name = seg.rsplit(",", 1)[-1]
                if any(c in name for c in '<>|"'):
                    name = name[max(name.rfind(c) for c in '<>|"') + 1:]
            name = name.strip().strip("'\"")
            out.append((name, m.group(1).strip().lower()))
        # A person shown by address alone ("To: ravi.k81@freemail.test", no name, so no angle brackets) is a
        # person of the header too: before, such an address was never seen at all.
        for m in textutil.EMAIL_RE.finditer(body):
            i, j = m.start() - 1, m.end()
            while i >= 0 and body[i] == " ":
                i -= 1
            while j < len(body) and body[j] == " ":
                j += 1
            if (i >= 0 and body[i] == "<") or (j < len(body) and body[j] == ">"):
                continue
            out.append(("", m.group(0).strip().lower()))
    return out


address_fits = textutil.address_fits


def _is_role(addr: str) -> bool:
    return addr.split("@", 1)[0] in ROLE_LOCALS


def _contact_owner(rf: _RawFact, where: Block, row: _RawRow, batch: _Batch) -> str | None:
    """Why a candidate email or phone is someone else's, or None. Models slip by copying the vendor's From
    address, the recruiter's, or a phone from the sender's signature; one wrong address would merge candidates."""
    ctx = batch.ctx
    name_ok = lambda name: bool(name) and (_name_window(row.tokens, _Loose(name)) is not None  # noqa: E731
                                           or any(_Loose(name).find(t) for t in row.short))
    if rf.field == "candidate_email":
        addr = rf.fact.value_norm
        if _is_role(addr) or _owner_side(addr, ctx):
            return _OWN_SIDE
        for b in ctx.blocks.values():
            if b.kind != "header":
                continue
            for label in ("From", "To", "Cc"):
                for name, a in _header_people(b.text or "", label):
                    if a == addr and name and not name_ok(name) and "@" not in name:
                        return _SOMEONE_ELSES
    if where.kind == "signature":
        # A signature belongs to the email's sender: it gives the candidate's address or phone only when the
        # candidate wrote the email.
        head = ctx.blocks.get(f"{batch.email_of(where.block_id)}.B0")
        senders = _header_people(head.text or "", "From") if head is not None else []
        if senders and not any(name_ok(n) for n, _ in senders):
            return _SOMEONE_ELSES
    return None


def _own_person(value: str, field: str, batch: _Batch) -> bool:
    """A contact value that is one of our own people: our address or company domain, or a name the batch's
    headers give to an address of ours ("Dana Whitfield <dana@acmetalent.test>")."""
    ctx = batch.ctx
    v = (value or "").strip()
    if field.endswith("_email"):
        return "@" in v and _owner_side(v, ctx)
    key = textutil.name_key(v)
    if not key:
        return False
    for b in ctx.blocks.values():
        if b.kind != "header":
            continue
        for label in ("From", "To", "Cc"):
            for name, addr in _header_people(b.text or "", label):
                if name and _owner_side(addr, ctx) and textutil.name_key(name) == key:
                    return True
    return False


def _owner_side(addr: str, ctx: VerifyContext) -> bool:
    """The owner's own address, or any address at the owner's company domain. A public mail domain (an owner
    on gmail.com) is no company: there only the owner's exact address is ours, never every gmail.com user."""
    addr = addr.lower()
    if ctx.owner_email and addr == ctx.owner_email.lower():
        return True
    dom = (ctx.owner_domain or "").lower()
    return bool(dom) and not classify.is_public_domain(dom) and addr.endswith("@" + dom)


def _header_facts(rows: list[_RawRow], batch: _Batch, task_id: int, round_: int) -> list[Fact]:
    ctx = batch.ctx
    want_recruiter = any((c.get("field") if isinstance(c, dict) else None) in ("recruiter_name", "recruiter_email")
                         for c in ctx.plan.columns or [])
    out: list[Fact] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        if not row.anchored:
            continue
        email = batch.email_of(row.about_cite)
        head = ctx.blocks.get(f"{email}.B0")
        if head is None or head.kind != "header":
            continue
        text = head.text or ""
        senders = _header_people(text, "From")
        recipients = _header_people(text, "To") + _header_people(text, "Cc")
        people = [(n, a) for n, a in senders + _header_people(text, "To")
                  if not _is_role(a) and not _owner_side(a, ctx)]
        # An address shown with no name is the row's person when it spells their name and is the only such
        # address of the header (two that fit: which is theirs is not known, so neither).
        bare = {a for n, a in people if (not n or "@" in n) and address_fits(a, row.about)}
        for name, addr in people:
            if name and "@" not in name:
                if not _name_window(row.tokens, _Loose(name)):
                    continue
            elif len(bare) != 1 or addr not in bare:
                continue
            key = (row.row_key, "candidate_email", addr)
            if key in seen:
                continue
            seen.add(key)
            out.append(_code_from_header(head, row, "candidate_email", addr, addr, text, task_id, round_))
        if want_recruiter:
            side = [p for p in senders if _owner_side(p[1], ctx)] or [p for p in recipients if _owner_side(p[1], ctx)]
            if side:
                name, addr = side[0]
                for fld, val in (("recruiter_name", name), ("recruiter_email", addr)):
                    key = (row.row_key, fld, f"{head.item_id}")
                    if val and key not in seen:
                        seen.add(key)
                        out.append(_code_from_header(head, row, fld, val, addr, text, task_id, round_))
    return out


def _code_from_header(head: Block, row: _RawRow, field: str, value: str, addr: str, text: str, task_id: int,
                      round_: int) -> Fact:
    k = text.lower().find(addr)
    q, qs, qe = _quote(text, k, k + len(addr)) if k >= 0 else (text[:QUOTE_MAX], 0, 0)
    if field == "recruiter_name":
        k = text.find(value)
        q, qs, qe = _quote(text, k, k + len(value)) if k >= 0 else (q, 0, 0)
    return Fact(fact_id=None, task_id=task_id, unit_id=head.unit_id, grp=f"hdr:{head.item_id}",
                row_key=row.row_key, about=row.about, field=field, value=value,
                value_norm=value.lower() if field != "recruiter_name" else textutil.norm(value),
                cite=head.block_id, block_id=head.block_id, item_id=head.item_id, blob=None, quote=q, q_start=qs,
                q_end=qe, verdict="ok", origin="header", round=round_)


# A tracker row is "Header: value | Header: value" (units._tracker_lines). Its own person's email and phone are
# copied by the program from the cells under such headers, never from a cell about someone else.
_TRACKER_NAME = re.compile(r"(?i)\b(?:candidate|consultant|resource|employee|full\s*name|name)\b")
_TRACKER_FIRST = re.compile(r"(?i)^\s*first\s*name\s*$")
_TRACKER_LAST = re.compile(r"(?i)^\s*(?:last\s*name|surname)\s*$")
_TRACKER_OTHER = re.compile(r"(?i)recruit|manager|vendor|client|account|sales|\blead\b|spoc|\bpoc\b|referr|"
                            r"reference|\bhr\b|supervisor|report|emergency|company|employer|partner|owner|"
                            r"\bam\b|\bbdm?\b|\bta\b|submitted\s*by|contact\s*person")
_TRACKER_EMAIL = re.compile(r"(?i)e-?mail")
_TRACKER_PHONE = re.compile(r"(?i)phone|mobile|\bcell\b|contact\s*(?:no|num|#)|\bph\b")


def _tracker_cells(text: str) -> list[tuple[str, str, int]]:
    """(header, value, where the value starts in text) for each cell of a tracker row."""
    out: list[tuple[str, str, int]] = []
    at = 0
    for part in (text or "").split(" | "):
        head, sep, value = part.partition(": ")
        if sep and value.strip():
            out.append((head.strip(), value.strip(), at + len(head) + len(sep) + (len(value) - len(value.lstrip()))))
        at += len(part) + 3
    return out


def _tracker_person(cells: list[tuple[str, str, int]]) -> str:
    """The name of the person a tracker row is about: its name cell, or its first and last name cells."""
    first = next((v for h, v, _ in cells if _TRACKER_FIRST.match(h)), "")
    last = next((v for h, v, _ in cells if _TRACKER_LAST.match(h)), "")
    if first and last:
        return f"{first} {last}"
    return next((v for h, v, _ in cells if _TRACKER_NAME.search(h) and not _TRACKER_OTHER.search(h)
                 and not _TRACKER_EMAIL.search(h) and not _TRACKER_PHONE.search(h)), "")


def _tracker_facts(rows: list[_RawRow], batch: _Batch, task_id: int, round_: int) -> list[Fact]:
    """Each row's email and phone copied from a tracker row of the batch that names the same person (by full
    name): the AI often leaves those cells out of a long sheet."""
    ctx = batch.ctx
    sheets: dict[str, list[tuple[Block, list[tuple[str, str, int]]]]] = {}
    for b in ctx.blocks.values():
        if b.kind != "tracker_row":
            continue
        cells = _tracker_cells(b.text or "")
        name = _tracker_person(cells)
        key = textutil.name_key(name)
        if key and len(textutil.name_tokens(name)) >= 2:       # a full name: "Ravi" alone could be anyone
            sheets.setdefault(key, []).append((b, cells))
    if not sheets:
        return []
    out: list[Fact] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        if not row.anchored or not row.row_key:
            continue
        for block, cells in sheets.get(row.row_key, []):
            for head, value, start in cells:
                if _TRACKER_OTHER.search(head):
                    continue
                if _TRACKER_EMAIL.search(head):
                    found = textutil.emails_in(value)
                    if len(found) != 1 or _owner_side(found[0], ctx):
                        continue
                    fld, val, norm = "candidate_email", found[0], found[0].lower()
                    k = value.lower().find(norm)
                    s0 = start + max(k, 0)
                    e0 = s0 + (len(norm) if k >= 0 else len(value))
                elif _TRACKER_PHONE.search(head):
                    norm = textutil.norm_phone(value)
                    if not norm:
                        continue
                    fld, val = "candidate_phone", textutil.phone_shown(value)
                    s0, e0 = start, start + len(value)
                else:
                    continue
                if (row.row_key, fld, norm) in seen:
                    continue
                seen.add((row.row_key, fld, norm))
                q, qs, qe = _quote(block.text or "", s0, e0)
                out.append(Fact(fact_id=None, task_id=task_id, unit_id=block.unit_id, grp=f"trk:{block.block_id}",
                                row_key=row.row_key, about=row.about, field=fld, value=val, value_norm=norm,
                                cite=block.block_id, block_id=block.block_id, item_id=block.item_id,
                                blob=block.blob, quote=q, q_start=qs, q_end=qe, verdict="ok", origin="tracker",
                                round=round_))
    return out


def code_facts(links: list[Link], round_: int) -> list[Fact]:
    """Facts copied by the program from the mailbox: the technology of each candidate link (from a resume or
    a submission subject), plus each candidate's emails and phones (once per candidate)."""
    out: list[Fact] = []
    seen_cands: set[int] = set()
    seen_tech: set[tuple[int, str, int, str]] = set()
    for link in links:
        key = link.name_key or textutil.name_key(link.name) or textutil.loose(link.name)
        if not key:
            continue
        grp = f"code:{link.cid}"
        origin = "resume" if link.how == "resume" else "subject"
        quote = (link.quote or "")[:QUOTE_MAX]
        label = (link.label or "").strip()
        if label and (link.cid, label, link.item_id, origin) not in seen_tech:
            seen_tech.add((link.cid, label, link.item_id, origin))
            k = quote.casefold().find(label.casefold())
            qs, qe = (k, k + len(label)) if k >= 0 else (0, 0)
            out.append(Fact(fact_id=None, task_id=0, unit_id=None, grp=grp, row_key=key, about=link.name,
                            field="technology", value=label, value_norm=label, cite="", block_id=None,
                            item_id=link.item_id, blob=link.blob, quote=quote, q_start=qs, q_end=qe, verdict="ok",
                            origin=origin, round=round_))
        if link.cid in seen_cands:
            continue
        seen_cands.add(link.cid)
        for fld, values in (("candidate_email", link.emails or []), ("candidate_phone", link.phones or [])):
            for v in values:
                if not v:
                    continue
                vn = v.lower() if fld == "candidate_email" else (textutil.norm_phone(v) or v)
                v = v if fld == "candidate_email" else textutil.phone_shown(v)
                out.append(Fact(fact_id=None, task_id=0, unit_id=None, grp=grp, row_key=key, about=link.name,
                                field=fld, value=v, value_norm=vn, cite="", block_id=None, item_id=link.item_id,
                                blob=link.blob, quote=v, q_start=0, q_end=len(v), verdict="ok", origin="resume",
                                round=round_))
    return out


_OWN_SIDE_KINDS = ("owner", "internal", "role")


def mailbox_directory(conn) -> dict[str, list[tuple]]:
    """Every name in the mailbox's people (the name a person writes under and every name others address them
    by), keyed by name_key: key -> [(pid, email, name, kind, phones)]. Names of one word are left out: "Ravi"
    alone is never enough to say whose address it is."""
    out: dict[str, list[tuple]] = {}
    for pid, email, name, names, key, kind, phones in conn.execute(
            "SELECT pid, email, name, names, name_key, kind, phones FROM ix.people"):
        try:
            seen = [n for n in json.loads(names or "[]") if isinstance(n, str)]
        except ValueError:
            seen = []
        try:
            ph = [p for p in json.loads(phones or "[]") if isinstance(p, str)]
        except ValueError:
            ph = []
        keys = {key or ""} | {textutil.name_key(n) for n in seen}
        for k in keys:
            if k and len(k.split()) >= 2:
                out.setdefault(k, []).append((pid, (email or "").lower(), name or "", kind or "", ph))
    return out


def _latest_item(conn, pid: int, sent: bool) -> int | None:
    role = "= 'from'" if sent else "IN ('to', 'cc')"
    r = conn.execute(
        f"""SELECT i.id FROM ix.person_items pi JOIN items i ON i.id = pi.item_id
            WHERE pi.pid = ? AND pi.role {role} AND {indexdb.eligible_sql('i')}
            ORDER BY i.date DESC, i.id DESC LIMIT 1""", (pid,)).fetchone()
    return int(r[0]) if r else None


def mailbox_facts(conn, directory: dict[str, list[tuple]], wanted: dict[str, str], round_: int) -> list[Fact]:
    """Each candidate's own email address and phone, copied by the program from the mailbox, for the names the
    AI gave rows (wanted: row_key -> the name as written). Two places, each used only when it names exactly
    one person:
      - the address book of the mailbox: the one outside person who writes under that name or is written to by
        it (with the phone in their own signature), cited to an email they sent, else one sent to them;
      - the candidates the index found: the emails and phones at the top of their resume.
    A name two outside people share, or one the owner's own side also uses, gives nothing."""
    out: list[Fact] = []
    for key in sorted(wanted):
        about = wanted[key]
        if not key or len(key.split()) < 2:
            continue
        people = directory.get(key, [])
        if not any(kind in _OWN_SIDE_KINDS for _, _, _, kind, _ in people):
            outside = {p[0]: p for p in people}
            if len(outside) == 1:
                pid, email, name, _, phones = next(iter(outside.values()))
                sent = _latest_item(conn, pid, True)
                item = sent if sent is not None else _latest_item(conn, pid, False)
                if item is not None and email:
                    shown = f"{name or about} <{email}>"
                    k = shown.find(email)
                    out.append(Fact(fact_id=None, task_id=0, unit_id=None, grp=f"mbx:{pid}", row_key=key,
                                    about=about, field="candidate_email", value=email, value_norm=email, cite="",
                                    block_id=None, item_id=item, blob=None, quote=shown, q_start=k,
                                    q_end=k + len(email), verdict="ok", origin="mailbox", round=round_))
                    if sent is not None:
                        for ph in phones:
                            norm = textutil.norm_phone(ph)
                            if norm:
                                out.append(Fact(fact_id=None, task_id=0, unit_id=None, grp=f"mbx:{pid}",
                                                row_key=key, about=about, field="candidate_phone",
                                                value=textutil.phone_shown(ph), value_norm=norm, cite="",
                                                block_id=None, item_id=sent, blob=None,
                                                quote=ph, q_start=0, q_end=len(ph), verdict="ok",
                                                origin="mailbox", round=round_))
        cands = conn.execute("SELECT cid, emails, phones, how, blob, item_id FROM ix.candidates "
                             "WHERE name_key = ? AND ambiguous = 0", (key,)).fetchall()
        if len(cands) != 1:
            continue
        cid, emails, phones, how, blob, item = cands[0]
        if item is None:
            continue
        origin = "resume" if how == "resume" else "mailbox"
        for fld, raw in (("candidate_email", emails), ("candidate_phone", phones)):
            try:
                values = [v for v in json.loads(raw or "[]") if isinstance(v, str) and v]
            except ValueError:
                values = []
            for v in values:
                norm = v.lower() if fld == "candidate_email" else textutil.norm_phone(v)
                if not norm:
                    continue
                v = v if fld == "candidate_email" else textutil.phone_shown(v)
                out.append(Fact(fact_id=None, task_id=0, unit_id=None, grp=f"code:{cid}", row_key=key, about=about,
                                field=fld, value=v, value_norm=norm, cite="", block_id=None, item_id=int(item),
                                blob=blob if origin == "resume" else None, quote=v, q_start=0, q_end=len(v),
                                verdict="ok", origin=origin, round=round_))
    return out


def _person_keys(name: str, names: str) -> set[str]:
    try:
        seen = [n for n in json.loads(names or "[]") if isinstance(n, str)]
    except ValueError:
        seen = []
    return {k for k in {textutil.name_key(name or "")} | {textutil.name_key(n) for n in seen} if k}


def conversation_facts(conn, rows: dict[str, tuple[str, set[int]]], others: set[str], round_: int) -> list[Fact]:
    """Each row's own address (and the phone in their signature) from the conversations the row was read from
    (rows: row_key -> (name as written, item ids)): the one outside person there whose name is the row's, else
    the one whose address, shown with no other name, spells it (address_fits). Two who fit, or a person whose
    name is another row's (others: every row key), give nothing."""
    out: list[Fact] = []
    for key in sorted(rows):
        about, items = rows[key]
        if len(key.split()) < 2 or not items:
            continue
        convs = [r[0] for r in conn.execute(
            "SELECT DISTINCT conv FROM ix.item_flags WHERE item_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(int(i) for i in items)),))]
        if not convs:
            continue
        people: dict[int, dict] = {}
        for pid, email, name, names, kind, phones, item, role in conn.execute(
                """SELECT p.pid, p.email, p.name, p.names, p.kind, p.phones, pi.item_id, pi.role
                   FROM ix.item_flags f JOIN ix.person_items pi ON pi.item_id = f.item_id
                   JOIN ix.people p ON p.pid = pi.pid
                   WHERE f.conv IN (SELECT value FROM json_each(?))""", (json.dumps(convs),)):
            email = (email or "").lower()
            if not email or kind in _OWN_SIDE_KINDS or _is_role(email):
                continue
            p = people.setdefault(pid, {"email": email, "keys": _person_keys(name, names), "kind": kind,
                                        "phones": phones, "sent": [], "got": []})
            (p["sent"] if role == "from" else p["got"]).append(int(item))
        named = [p for p in people.values() if key in p["keys"]]
        if not named:
            toks = set(key.split())
            named = [p for p in people.values()
                     if not (p["keys"] & (others - {key}))
                     and (not p["keys"] or (p["kind"] == "freemail" and any(toks & set(k.split()) for k in p["keys"])))
                     and address_fits(p["email"], about)]
        if len(named) != 1:
            continue
        p = named[0]
        item = max(p["sent"]) if p["sent"] else max(p["got"])
        shown = p["email"]
        out.append(Fact(fact_id=None, task_id=0, unit_id=None, grp=f"mbx:{p['email']}", row_key=key, about=about,
                        field="candidate_email", value=p["email"], value_norm=p["email"], cite="", block_id=None,
                        item_id=item, blob=None, quote=shown, q_start=0, q_end=len(shown), verdict="ok",
                        origin="mailbox", round=round_))
        if p["sent"]:
            try:
                phones = [x for x in json.loads(p["phones"] or "[]") if isinstance(x, str)]
            except ValueError:
                phones = []
            for ph in phones:
                norm = textutil.norm_phone(ph)
                if norm:
                    out.append(Fact(fact_id=None, task_id=0, unit_id=None, grp=f"mbx:{p['email']}", row_key=key,
                                    about=about, field="candidate_phone", value=textutil.phone_shown(ph),
                                    value_norm=norm, cite="",
                                    block_id=None, item_id=max(p["sent"]), blob=None, quote=ph, q_start=0,
                                    q_end=len(ph), verdict="ok", origin="mailbox", round=round_))
    return out


# ---------------------------------------------------------------------------------------------------------------

def reason(f: Fact) -> str:
    """The plain reason a fact is in Needs review."""
    if f.note:
        return f.note
    if f.verdict == "bad_cite" and f.block_id:
        return _NAME_NOT_FOUND
    if f.verdict == "bad_value" and f.field in COMPANY_FIELDS and 1 <= len(f.value or "") <= VALUE_MAX \
            and not _MASKED.search(f.value or ""):
        return _OWN_COMPANY
    return REASONS.get(f.verdict, "could not be checked")


def context(store, conn, units: list[Unit], plan: Plan) -> VerifyContext:
    """Everything verify needs about a batch's units. `conn` is a mail.db connection with ix attached
    (or None, when there is no index: then doc types, candidates and the owner are unknown)."""
    blocks: dict[str, Block] = {}
    umap: dict[str, Unit] = {}
    item_ids: set[int] = set()
    cids: set[int] = set()
    for u in units:
        umap[u.unit_id] = u
        for b in store.blocks(u.unit_id):
            blocks[b.block_id] = b
            if b.item_id is not None:
                item_ids.add(b.item_id)
        item_ids.update(i for i in u.item_ids or [] if i is not None)
        cids.update(c for c in u.cids or [] if c is not None)
    item_dates: dict[int, date] = {}
    tz = textutil.tz_minutes(store.get("tz_min"))      # the user's day: "today" in an evening email is that day
    for item_id, meta in store.items_meta(sorted(item_ids)).items():
        try:
            item_dates[item_id] = textutil.email_date(meta.date, tz)
        except (TypeError, ValueError):
            continue
    doc_types: dict[int, str] = {}
    candidates: dict[int, dict] = {}
    owner = {"email": "", "domain": "", "names": []}
    if conn is not None and indexdb.has_index(conn):
        owner = indexdb.owner(conn) or owner
        ids = sorted(item_ids)
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for item_id, doc_type in conn.execute(
                    f"SELECT item_id, doc_type FROM ix.item_flags WHERE item_id IN ({marks})", chunk):
                doc_types[item_id] = doc_type
        cl = sorted(cids)
        for i in range(0, len(cl), 500):
            chunk = cl[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for cid, name, key, emails, phones, blob in conn.execute(
                    f"SELECT cid, name, name_key, emails, phones, blob FROM ix.candidates WHERE cid IN ({marks})",
                    chunk):
                candidates[cid] = {"name": name or "", "name_key": key or "", "emails": _json_list(emails),
                                   "phones": _json_list(phones), "blob": blob}
    return VerifyContext(blocks=blocks, units=umap, item_dates=item_dates, doc_types=doc_types,
                         candidates=candidates, owner_email=(owner.get("email") or "").lower(),
                         owner_domain=(owner.get("domain") or "").lower(), owner_names=list(owner.get("names") or []),
                         plan=plan)


def _json_list(raw) -> list:
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
