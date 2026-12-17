"""Follow-up changes to an answer table.

parse_local() understands common sentences ("hide rate", "only 2025", "include offers", "remove duplicates") and
turns them into table operations with no AI. Anything else becomes one REFINE call in the ask's child process
(run_ai_refine). followup() says which background tasks an operation needs (reading a new field, widening the
search, reading more conversations); enqueue_ai_ops() turns an added field into extract tasks over units that were
already read.
"""

from __future__ import annotations

import calendar
from datetime import date
import difflib
import json
import logging
import re
import time
from typing import Callable

from . import askchat, askplan, askread, cues, llm, prompts, skills, table, textutil
from .aitypes import BadOutput, ChatRequest, ChatResult, OutputTruncated, Refused, RequestTooLarge
from .mask import Masker
from .askstore import STATIC_ROUTES, AskStore, Filters, Plan, Task, VersionConflict

log = logging.getLogger("pstviewer.ask")

REFINE_MAX_OUTPUT = 900
READ_MORE_DEFAULT = 50
READ_MORE_MAX = 400             # conversations one "read more" adds at most (a bigger read shows its cost first)
MAX_OPS = 20
_FILTER_KEYS = ("events", "event_filter_required", "skills", "skill_meaning", "date_from", "date_to",
                "date_meaning", "company")
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), 1)}
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|" \
         r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_YEAR = r"(?:19|20)\d\d"
_RANGE_SEP = r"\s*(?:-|–|—|to|through|thru|until)\s*"

# Words staff use for fields, beyond the labels and field names.
FIELD_SYNONYMS = {
    "visa": "work_authorization", "visa status": "work_authorization", "work auth": "work_authorization",
    "work authorization": "work_authorization", "authorization": "work_authorization",
    "bill rate": "rate", "pay rate": "rate", "rate": "rate", "rates": "rate", "pay": "rate",
    "client": "end_client", "end client": "end_client", "customer": "end_client",
    "prime": "prime_vendor", "prime vendor": "prime_vendor", "implementation partner": "implementation_partner",
    "ip": "implementation_partner", "integrator": "implementation_partner", "vendor": "vendor",
    "phone": "candidate_phone", "phone number": "candidate_phone", "mobile": "candidate_phone",
    "email": "candidate_email", "email address": "candidate_email", "e-mail": "candidate_email",
    "name": "candidate_name", "candidate": "candidate_name", "candidate name": "candidate_name",
    "recruiter": "recruiter_name", "recruiter email": "recruiter_email",
    "vendor contact": "vendor_contact_name", "vendor contact email": "vendor_contact_email",
    "location": "location", "city": "location", "job id": "job_id", "req id": "job_id", "requirement id": "job_id",
    "start date": "start_date", "start": "start_date", "end date": "end_date", "title": "job_title",
    "job title": "job_title", "role": "job_title", "position": "job_title", "skill": "technology",
    "skills": "technology", "technology": "technology", "tech": "technology", "terms": "rate_terms",
    "tax terms": "rate_terms", "rate terms": "rate_terms", "c2c": "rate_terms", "event": "event", "status": "event",
    "event date": "event_date", "date": "event_date", "note": "note", "notes": "note",
    "latest email": "last_email", "last email": "last_email", "latest email date": "last_email",
    "last email date": "last_email", "date of the latest email": "last_email", "last contact": "last_email",
    "last contacted": "last_email", "last heard": "last_email", "most recent email": "last_email",
}
_EVENT_WORDS = {
    "start": "start", "starts": "start", "started": "start", "starting": "start", "joined": "start",
    "placement": "placed", "placements": "placed", "placed": "placed",
    "timesheet": "working", "timesheets": "working", "invoice": "working", "invoices": "working",
    "working": "working",
    "offer": "offer", "offers": "offer", "accepted offers": "offer_accepted", "offer accepted": "offer_accepted",
    "submission": "submitted", "submissions": "submitted", "submitted": "submitted",
    "interview": "interview", "interviews": "interview", "interviewed": "interview",
    "requirement": "requirement", "requirements": "requirement", "rejection": "rejected", "rejections": "rejected",
    "rejected": "rejected", "withdrawn": "withdrawn", "withdrawals": "withdrawn", "ended": "end", "ends": "end",
}


# "how many placements, by client", "count them by vendor", "how many per month?", "group by client": the rows
# shown, counted by one of the table's columns (table.count_by), with no AI
_COUNT_BY = re.compile(
    r"(?i)^\s*(?:(?:and|so|now|ok(?:ay)?|please|pls|also)[\s,]+)*"
    r"(?:how\s+many(?:\s+[\w'-]+){0,3}?|count(?:\s+[\w'-]+){0,3}?|(?:the\s+)?(?:number|count|total)\s+of(?:\s+[\w'-]+){0,3}?|"
    r"group(?:\s+(?:them|those|these|it|the\s+rows))?|tally(?:\s+them)?|break\s+(?:it|them|this)\s+down)"
    r"[\s,]+(?:by|per|for\s+each|for\s+every|in\s+each|under\s+each)\s+(?:the\s+|each\s+|their\s+)?"
    r"([a-z][\w .'/-]{1,40}?)(?:\s+(?:please|pls|column|wise))?\s*[?.!]*\s*$")
_COUNT_BY_WORDS = {"sender": "from", "senders": "from", "recipient": "to", "recipients": "to", "who sent": "from",
                   "clients": "end_client", "customers": "end_client", "vendors": "vendor", "companies": "company",
                   "company": "company", "candidates": "candidate_name", "people": "person", "person": "person",
                   "kind": "kind", "type": "kind", "folders": "folder"}


# a whole question: "how many placements did we make in 2026, by client?"
_COUNT_BY_ASKED = re.compile(
    r"(?is)^\s*(?:how\s+many|count|(?:the\s+)?(?:number|count|total)\s+of)\b.*?[\s,(]"
    r"(?:by|per|for\s+each|for\s+every|broken\s+down\s+by|grouped\s+by|split\s+by)\s+(?:the\s+|each\s+)?"
    r"([a-z][\w .'/-]{1,40}?)\s*\)?\s*[?.!]*\s*$")


def parse_count_by(text: str, columns: list[dict], *, question: bool = False) -> dict | None:
    """{"col": the column, "period": "month" | "year" | None} when a message asks for the rows counted by one of
    the table's columns ("how many placements by client", "count them per month"); None otherwise (also when it
    names no column of this table: "how many emails did Ravi send by March" is a question of its own).
    question: the question the table answers ("how many placements did we make in 2026, by client")."""
    m = (_COUNT_BY_ASKED if question else _COUNT_BY).match(text or "")
    if not m:
        return None
    phrase = m.group(1).strip()
    shown = [c for c in columns if not c.get("hidden")]
    if phrase.casefold() in ("month", "months", "year", "years"):
        dated = [c for c in shown if c.get("field") in table.DATE_FIELDS or
                 re.search(r"(?i)\bdate\b", str(c.get("label") or ""))]
        return {"col": dated[0], "period": "year" if phrase.casefold().startswith("year") else "month"} \
            if dated else None
    for cols in (shown, columns):       # a hidden column ("folder") counts too, when no shown one is meant
        col = _match_column(phrase, cols)
        if col is None and phrase.casefold() in _COUNT_BY_WORDS:
            want = _COUNT_BY_WORDS[phrase.casefold()]
            col = next((c for c in cols if want in (c.get("field"), c.get("key"))), None)
        if col is None and phrase.casefold().endswith("s"):
            col = _match_column(phrase[:-1], cols)
        if col is not None:
            return {"col": col, "period": None}
    return None


def _clean_text(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t.rstrip(" .!?;,")


def _norm_label(s: str) -> str:
    s = (s or "").casefold().replace("_", " ")
    s = re.sub(r"^(the|a|an)\s+", "", s.strip())
    s = re.sub(r"\s+columns?$", "", s)
    return re.sub(r"\s+", " ", s).strip(" '\"")


def _match_column(phrase: str, columns: list[dict]) -> dict | None:
    """The column a phrase names: its label or field (case-insensitive), a known synonym, then a close match."""
    want = _norm_label(phrase)
    if not want:
        return None
    for c in columns:
        if want in (_norm_label(c.get("label", "")), _norm_label(c.get("field", "")), _norm_label(c.get("key", ""))):
            return c
    syn = FIELD_SYNONYMS.get(want)
    if syn:
        hit = next((c for c in columns if c.get("field") == syn), None)
        if hit:
            return hit
    best, score = None, 0.0
    for c in columns:
        for name in (_norm_label(c.get("label", "")), _norm_label(c.get("field", ""))):
            r = difflib.SequenceMatcher(None, want, name).ratio()
            if r > score:
                best, score = c, r
    return best if score >= 0.8 else None


def _field_for(phrase: str) -> str | None:
    want = _norm_label(phrase)
    if not want:
        return None
    if want in FIELD_SYNONYMS:
        return FIELD_SYNONYMS[want]
    for f in prompts.FIELDS:
        if f.startswith("col_"):
            continue
        if want in (_norm_label(f), _norm_label(prompts.FIELD_LABELS.get(f, ""))):
            return f
    best, score = None, 0.0
    for f in prompts.FIELDS:
        if f.startswith("col_"):
            continue
        for name in (_norm_label(f), _norm_label(prompts.FIELD_LABELS.get(f, ""))):
            r = difflib.SequenceMatcher(None, want, name).ratio()
            if r > score:
                best, score = f, r
    return best if score >= 0.8 else None


def _set_filters(**changes) -> dict:
    op = {"op": "set_filters"}
    op.update({k: None for k in _FILTER_KEYS})
    op.update(changes)
    return op


def _month_num(word: str) -> int | None:
    return _MONTHS.get((word or "").casefold()[:3])


def _month_end(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


def _iso_ok(s: str) -> bool:
    try:
        date.fromisoformat(s)
    except ValueError:
        return False
    return True


# "people who started after April 2024", "those placed since 2024", "candidates interviewed in May 2024": the verb
# names an event, and the date is that event's date
_LEAD_IN = re.compile(r"^(?:(?:the\s+)?(?:people|persons|candidates|consultants|developers|devs|ones|those|rows|"
                      r"placements|starts|hires)\s+)?(?:(?:who|that|which)\s+)?(?:(?:have|had|were|was|got)\s+)?"
                      r"(started|joined|began|placed|start|join|submitted|interviewed|rejected)\s+"
                      r"(?=(?:in|during|from|since|after|before|until|till|between|on or after|up to|through|\d|"
                      r"[a-z]+\s+\d))")
_LEAD_VERBS = {"began": "started", "join": "joined"}


def _parse_dates(t: str, current: Filters) -> dict | None:
    """set_filters changes for a date sentence, or None. `current` are the answer's filters now."""
    low = t.casefold()
    if re.fullmatch(r"(?:use |the )?dates? (?:mean|means|are|is) (?:the )?(?:email|sent|received)(?: dates?)?|"
                    r"use (?:the )?email dates?|by email dates?", low):
        return {"date_meaning": "email"}
    if re.fullmatch(r"(?:use |the )?dates? (?:mean|means|are|is) (?:the )?(?:event|start|placement)(?: dates?)?|"
                    r"use (?:the )?(?:event|start) dates?", low):
        return {"date_meaning": "event"}
    if re.fullmatch(r"(?:any|all) dates?|no date (?:limit|filter)|(?:remove|clear) (?:the )?dates?(?: filter)?", low):
        return {"date_from": "", "date_to": ""}
    body = re.sub(r"^(?:only|just|show only|show)\s+", "", low)
    body = re.sub(r"\s+only$", "", body)
    lead = _LEAD_IN.match(body)
    change = _date_range(body[lead.end():] if lead else body)
    if change is None or lead is None:
        return change
    return _with_event(change, lead.group(1), current)


def _with_event(change: dict, verb: str, current: Filters) -> dict:
    """A date said about an event keeps that event: "those placed since 2024" shows placements since 2024, never
    every submission since 2024. The rows become the answer's own events of that kind (a placements answer stays
    as it is), or that kind of event when the answer has none (the search then widens)."""
    evs = _event_list(_LEAD_VERBS.get(verb, verb)) or []
    kind = set(cues.PLACED_EVENTS) if _expand(evs) <= cues.PLACED_EVENTS else set(evs)
    have = _expand(current.events) if current.event_filter_required else set()
    keep = (have & kind) or kind
    return {**change, "events": sorted(keep, key=lambda e: (-cues.EVENT_RANK.get(e, 0), e)),
            "event_filter_required": True, "date_meaning": "event"}


def _date_range(body: str) -> dict | None:
    """date_from / date_to for a plain date phrase ("2024", "May 2024", "since March 2024"), or None."""
    body = re.sub(r"^(?:in|during|for)\s+", "", body)
    m = re.fullmatch(r"(?:from|between)?\s*(\d{4}-\d{2}-\d{2})\s*(?:to|and|until|through|-)\s*(\d{4}-\d{2}-\d{2})", body)
    if m and _iso_ok(m.group(1)) and _iso_ok(m.group(2)):
        a, b = sorted((m.group(1), m.group(2)))
        return {"date_from": a, "date_to": b}
    m = re.fullmatch(rf"({_YEAR})", body)
    if m:
        y = int(m.group(1))
        return {"date_from": f"{y}-01-01", "date_to": f"{y}-12-31"}
    m = re.fullmatch(rf"({_MONTH})(?:\s+({_YEAR}))?{_RANGE_SEP}({_MONTH})\s+({_YEAR})", body)
    if m:
        m1, m2 = _month_num(m.group(1)), _month_num(m.group(3))
        y2 = int(m.group(4))
        y1 = int(m.group(2)) if m.group(2) else (y2 if m1 <= m2 else y2 - 1)
        return {"date_from": f"{y1}-{m1:02d}-01", "date_to": _month_end(y2, m2)}
    m = re.fullmatch(rf"({_MONTH})\s+({_YEAR})", body)
    if m:
        mo, y = _month_num(m.group(1)), int(m.group(2))
        return {"date_from": f"{y}-{mo:02d}-01", "date_to": _month_end(y, mo)}
    m = re.fullmatch(rf"between\s+(?:({_MONTH})\s+)?({_YEAR})\s+and\s+(?:({_MONTH})\s+)?({_YEAR})", body)
    if m:
        m1 = _month_num(m.group(1)) if m.group(1) else 1
        m2 = _month_num(m.group(3)) if m.group(3) else 12
        return {"date_from": f"{int(m.group(2))}-{m1:02d}-01", "date_to": _month_end(int(m.group(4)), m2)}
    m = re.fullmatch(rf"(?:from|since|starting|starting from|on or after)\s+(?:({_MONTH})\s+)?({_YEAR})", body)
    if m:
        mo = _month_num(m.group(1)) if m.group(1) else 1
        return {"date_from": f"{int(m.group(2))}-{mo:02d}-01"}
    m = re.fullmatch(rf"(?:before|until|till|up to|through)\s+(?:({_MONTH})\s+)?({_YEAR})", body)
    if m:
        y = int(m.group(2))
        if m.group(1):
            mo = _month_num(m.group(1))
            if body.startswith(("until", "till", "up to", "through")):
                return {"date_to": _month_end(y, mo)}
            return {"date_to": _month_end(y - 1, 12) if mo == 1 else _month_end(y, mo - 1)}
        if body.startswith(("until", "till", "up to", "through")):
            return {"date_to": f"{y}-12-31"}
        return {"date_to": f"{y - 1}-12-31"}
    m = re.fullmatch(rf"after\s+(?:({_MONTH})\s+)?({_YEAR})", body)
    if m:
        y = int(m.group(2))
        if m.group(1):
            mo = _month_num(m.group(1))
            return {"date_from": f"{y + 1}-01-01" if mo == 12 else f"{y}-{mo + 1:02d}-01"}
        return {"date_from": f"{y + 1}-01-01"}
    return None


def _event_list(word: str) -> list[str] | None:
    """Event codes a few words name: "started", "the started ones", "placed candidates"."""
    word = re.sub(r"^(?:the|those|people|candidates)\s+", "", word.strip().casefold())
    word = re.sub(r"\s+(?:ones|ones only|only|people|candidates|rows)$", "", word)
    code = _EVENT_WORDS.get(word)
    if code is None:
        return None
    if code == "placed":
        return sorted(cues.PLACED_EVENTS, key=lambda e: -cues.EVENT_RANK.get(e, 0))
    return [code]


def _parse_events(t: str, current: Filters) -> dict | None:
    low = t.casefold()
    m = re.fullmatch(r"(?:only|just|show only)\s+(?:the\s+)?(?:those who\s+|people who\s+|candidates who\s+)?"
                     r"([a-z ]+?)", low)
    if m:
        evs = _event_list(m.group(1))
        if evs:
            return {"events": evs, "event_filter_required": True}
    m = re.fullmatch(r"(?:also\s+)?(?:include|show|add|count)\s+(?:the\s+)?(?:all\s+)?([a-z ]+?)(?:\s+too|\s+as well)?",
                     low)
    if m:
        word = m.group(1).strip()
        if word in ("everything", "all events", "any event", "all", "every event", "everyone"):
            return {"event_filter_required": False}
        evs = _event_list(word)
        if evs:
            have = list(current.events or [])
            if "placed" in have:
                have = sorted(set(have) | cues.PLACED_EVENTS, key=lambda e: -cues.EVENT_RANK.get(e, 0))
            merged = have + [e for e in evs if e not in have]
            return {"events": merged, "event_filter_required": True}
    return None


def _parse_skills(t: str, current: Filters) -> dict | None:
    low = t.casefold()
    if re.search(r"\banywhere (?:in|on) (?:the |their )?(?:resume|cv)\b|\b(?:resume|cv) counts\b|"
                 r"\bon (?:the|their) (?:resume|cv) (?:is )?(?:enough|ok|fine)\b", low):
        return {"skill_meaning": "any"}
    if re.fullmatch(r"(?:only )?(?:when )?(?:the )?skill (?:must be|is) (?:the|for the) job'?s?|"
                    r"only (?:the )?job'?s? skill", low):
        return {"skill_meaning": "job"}
    m = re.fullmatch(r"(?:also|and)\s+(?:search|look for|find|include|add)\s+(?:for\s+)?(.{1,40})", t, flags=re.I)
    if m:
        term = m.group(1).strip(" '\"")
        if not term:
            return None
        terms = [_family_or_word(x) for x in list(current.skills or []) + list(current.skill_words or [])]
        if term.casefold() not in {x.casefold() for x in terms}:
            terms.append(term)
        return {"skills": terms}
    m = re.fullmatch(r"(?:only|just)\s+(.{1,40})", t, flags=re.I)
    if m and skills.resolve(m.group(1).strip()) is not None:
        return {"skills": [m.group(1).strip()]}
    return None


def _family_or_word(x: str) -> str:
    for s in skills.TAXONOMY:
        if s.family == x:
            return s.label
    return x


def _parse_company(t: str, companies: list[str]) -> dict | None:
    """A client filter: "any client"; "only client X" / "only at X" (the user says X is a company); or a bare
    "only X" when X is a company this answer has seen. Any other "only ..." ("only C2C", "only remote") is not a
    client: it is left to the AI refine."""
    low = t.casefold()
    if re.fullmatch(r"(?:any|all|every) (?:client|clients|company|companies|customer|customers)|"
                    r"(?:remove|clear|drop) (?:the )?client(?: filter)?", low):
        return {"company": ""}
    m = re.fullmatch(r"(?:only|just)\s+(?:(at|for|with)\s+)?(?:(?:the\s+)?(client|company|customer|vendor)\s+)?"
                     r"(?:(at)\s+)?(.{2,60})", t, flags=re.I)
    if m:
        name = m.group(4).strip(" '\"")
        if not name or re.search(r"\d{4}", name) or _event_list(name) or skills.resolve(name):
            return None
        if re.match(r"(?:rows?|those|the ones|people|candidates)\b", name, flags=re.I):
            return None
        said = bool(m.group(1) or m.group(2) or m.group(3))
        return {"company": name} if said or _known_company(name, companies) else None
    return None


def _known_company(name: str, companies: list[str]) -> bool:
    want = textutil.loose(name)
    if len(want) < 3:
        return False
    return any(want in have or (len(have) >= 3 and have in want) for have in map(textutil.loose, companies or []))


_COMPARE = (("before", "before"), ("after", "after"), ("at least", "gte"), ("over", "gte"), ("above", "gte"),
            (">=", "gte"), (">", "gte"), ("at most", "lte"), ("under", "lte"), ("below", "lte"), ("<=", "lte"),
            ("<", "lte"))


def _parse_row_filter(t: str, columns: list[dict]) -> list[dict] | None:
    m = re.fullmatch(r"(only|keep|show only|remove|drop|delete|hide)\s+(?:the\s+)?(?:rows?|ones|those|people|"
                     r"persons|contacts|e-?mails|mails|messages)\s+(?:where|with|whose|(?:that|who|which)\s+(?:have|has)|"
                     r"having)\s+(.+)", t, flags=re.I)
    if not m:
        m2 = re.fullmatch(r"only\s+(?:rows?\s+)?(?:where|with)\s+(.+)", t, flags=re.I)
        if not m2:
            return None
        verb, rest = "only", m2.group(1)
    else:
        verb, rest = m.group(1).casefold(), m.group(2)
    keep = verb in ("only", "keep", "show only")
    low = rest.casefold()
    for word in (" is empty", " is blank", " is missing", " is not stated"):
        if low.endswith(word):
            col = _match_column(rest[:-len(word)], columns)
            return [{"op": "filter_rows", "column": col["key"], "match": "empty" if keep else "not_empty"}] if col else None
    for words, match in _COMPARE:
        parts = re.split(rf"\s+(?:is\s+)?{re.escape(words)}\s+", rest, maxsplit=1, flags=re.I)
        if len(parts) == 2:
            col = _match_column(parts[0], columns)
            if col and keep:
                return [{"op": "filter_rows", "column": col["key"], "match": match, "value": parts[1].strip(" '\"")}]
            if col:
                flipped = {"before": "after", "after": "before", "gte": "lte", "lte": "gte"}[match]
                return [{"op": "filter_rows", "column": col["key"], "match": flipped, "value": parts[1].strip(" '\"")}]
    parts = re.split(r"\s+(?:is|contains|includes|has|=|equals|says|mentions)\s+", rest, maxsplit=1, flags=re.I)
    if len(parts) == 2:
        col = _match_column(parts[0], columns)
        if col is None:
            return None
        value = parts[1].strip(" '\"")
        exact = bool(re.search(r"\s(?:=|equals)\s", rest, flags=re.I))
        if keep:
            return [{"op": "filter_rows", "column": col["key"], "match": "equals" if exact else "contains",
                     "value": value}]
        return [{"op": "filter_rows", "column": col["key"], "match": "not_contains", "value": value}]
    col = _match_column(rest, columns)
    if col:
        return [{"op": "filter_rows", "column": col["key"], "match": "not_empty" if keep else "empty"}]
    return None


def _parse_columns(t: str, columns: list[dict], plan: Plan) -> list[dict] | None:
    m = re.fullmatch(r"(?:rename|call)\s+(?:the\s+)?(.+?)(?:\s+column)?\s+(?:to|as)\s+(.{1,60})", t, flags=re.I)
    if m:
        col = _match_column(m.group(1), columns)
        label = m.group(2).strip(" '\"")
        return [{"op": "rename_column", "column": col["key"], "label": label}] if col and label else None
    # a list of emails: "oldest first", "sort by oldest first", "newest first", "ordered by newest first": by its
    # one date column (never "the oldest ones", "oldest 5": which of them, for the AI)
    m = re.fullmatch(r"(?:(?:sort(?:ed)?|order(?:ed)?)\s+(?:it\s+|them\s+|rows\s+|the\s+(?:list|e-?mails)\s+)?"
                     r"(?:by\s+)?)?(oldest|earliest|newest|latest|most recent)\s+first", t, flags=re.I)
    if m and plan.route in ("mails", "files"):
        col = next((c for c in columns if c.get("key") == "date"), None)
        desc = m.group(1).casefold() in ("newest", "latest", "most recent")
        return [{"op": "sort", "column": "date", "order": "desc" if desc else "asc"}] if col else None
    m = re.fullmatch(r"sort(?:ed)?\s+(?:it\s+|them\s+|rows\s+)?by\s+(.+?)"
                     r"(?:,?\s+(newest|latest|most recent|oldest|earliest|asc|ascending|desc|descending|"
                     r"highest|lowest|a to z|z to a)(?:\s+first)?)?", t, flags=re.I)
    if m:
        col = _match_column(m.group(1), columns)
        way = (m.group(2) or "").casefold()
        desc = way in ("newest", "latest", "most recent", "desc", "descending", "highest", "z to a")
        return [{"op": "sort", "column": col["key"], "order": "desc" if desc else "asc"}] if col else None
    m = re.fullmatch(r"(?:hide|remove|drop|delete)\s+(?:the\s+)?(.+?)(?:\s+columns?)?", t, flags=re.I)
    if m and not re.match(r"(?:duplicates?|rows?)\b", m.group(1), flags=re.I):
        col = _match_column(m.group(1), columns)
        return [{"op": "hide_column", "column": col["key"]}] if col else None
    m = re.fullmatch(r"(?:show|unhide|display)\s+(?:the\s+)?(.+?)(?:\s+columns?)?", t, flags=re.I)
    if m:
        col = _match_column(m.group(1), columns)
        if col:
            return [{"op": "show_column", "column": col["key"]}]
    m = re.fullmatch(r"add\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?(?:column|field)\s+(?:for|with|showing|of|called|named)"
                     r"\s+(?:the\s+|their\s+)?(.{2,40})", t, flags=re.I) or \
        re.fullmatch(r"(?:add|include|show)\s+(?:a\s+|an\s+|the\s+|their\s+)?(.+?)\s+columns?", t, flags=re.I) or \
        re.fullmatch(r"add\s+(?:a\s+|an\s+|the\s+|their\s+|his\s+|her\s+)?(.{2,40})", t, flags=re.I)
    if m and plan.route not in STATIC_ROUTES:
        phrase = m.group(1).strip(" '\"")
        col = _match_column(phrase, columns)
        if col:
            return [{"op": "show_column", "column": col["key"]}]
        field = _field_for(phrase)
        if field is None:
            used = {c.get("field") for c in columns}
            field = next((f for f in ("col_1", "col_2", "col_3", "col_4") if f not in used), None)
            if field is None:
                return None
        label = phrase[:1].upper() + phrase[1:]
        return [{"op": "add_column", "field": field, "label": label[:60]},
                {"op": "add_field", "field": field, "label": label[:60]}]
    if m and plan.route in STATIC_ROUTES:
        col = _match_column(m.group(1), columns)
        return [{"op": "show_column", "column": col["key"]}] if col else None
    return None


_ROW_NOUNS = (r"(?:people|persons|contacts|names|ones|those|rows|e-?mails|mails|messages|entries|records|results|"
              r"addresses|senders|recipients|companies|folks|guys)")
_ROW_PREP = (r"(?:from|at|with|in|of|about|on|for|named|called|mentioning|containing|including|"
             r"(?:that|which|who)\s+(?:mention|mentions|contain|contains|include|includes)|related\s+to)")
_ROW_WHO = r"(?:(?:who|that|which)\s+(?:are|is|were|was|come|comes|came|work|works)\s+)?"
_KEEP_MENTION = (
    re.compile(rf"(?:(?:please\s+)?(?:show|give|list)\s+(?:me\s+)?)?(?:only|just)\s+(?:show\s+|keep\s+|list\s+)?"
               rf"(?:the\s+)?(?:{_ROW_NOUNS}\s+)?{_ROW_WHO}(?:{_ROW_PREP}\s+)?(.+?)(?:\s+only)?", re.I),
    re.compile(rf"(?:show\s+(?:me\s+)?|keep\s+|list\s+)?(?:the\s+)?{_ROW_NOUNS}\s+{_ROW_WHO}{_ROW_PREP}\s+(.+?)\s+only",
               re.I),
    re.compile(r"filter\s+(?:it\s+|them\s+|this\s+|the\s+list\s+|the\s+table\s+)?(?:down\s+)?(?:to|by|on|for)\s+(.+)",
               re.I),
    re.compile(rf"(?:keep|narrow\s+(?:it\s+|this\s+)?(?:down\s+)?to)\s+(?:only\s+)?(?:the\s+)?(?:{_ROW_NOUNS}\s+)?"
               rf"{_ROW_WHO}(?:{_ROW_PREP}\s+)?(.+)", re.I),
)
_DROP_MENTION = (
    re.compile(rf"(?:remove|drop|exclude|leave\s+out|take\s+out|hide|skip|without|except|not)\s+(?:the\s+)?"
               rf"(?:{_ROW_NOUNS}\s+)?{_ROW_WHO}(?:{_ROW_PREP}\s+)?(.+)", re.I),
    re.compile(rf"(?:no|none\s+of\s+the)\s+{_ROW_NOUNS}\s+{_ROW_WHO}{_ROW_PREP}\s+(.+)", re.I),
)
_NOT_A_VALUE = frozenset({"it", "them", "this", "that", "these", "those", "ones", "rows", "people", "one", "row",
                          "duplicates", "duplicate", "the", "a", "an", "me", "us", "all", "everything", "everyone"})


def parse_mention(text: str) -> dict | None:
    """A word to keep (or drop) the rows that mention it, in any cell: "only people from bluepeak", "just the
    ones at larkspurtech.test", "filter to selma", "remove the ones from contoso". For lists the program built
    without the AI (people, emails), where there is no search to run again. None when the sentence is not one.
    Returns {"match": "contains" | "not_contains", "value": word}."""
    t = _clean_text(text)
    if not t or len(t) > 200:
        return None
    for match, patterns in (("contains", _KEEP_MENTION), ("not_contains", _DROP_MENTION)):
        for rx in patterns:
            m = rx.fullmatch(t)
            if not m:
                continue
            value = re.sub(r"^(?:the|a|an)\s+", "", m.group(1).strip(" '\"“”‘’"), flags=re.I)
            value = re.sub(r"\s+(?:please|ones|people|only)$", "", value, flags=re.I).strip(" '\"“”‘’")
            if _plain_value(value) and not role_word(value):
                return {"match": match, "value": value}
    return None


# What someone is to this mailbox ("only vendors", "remove the recruiters"): a kind of person, never a word to look
# for in the rows ("vendor" would keep 30 "Vendor Desk" rows and drop real vendor contacts). The AI reads it, or a
# role column when the table has one.
ROLE_WORDS = frozenset("""
vendor vendors client clients candidate candidates recruiter recruiters customer customers supplier suppliers
partner partners contractor contractors consultant consultants employer employers employee employees agency
agencies prime primes integrator integrators colleague colleagues coworker coworkers manager managers
""".split())
ROLE_COLUMNS = ("role", "type", "kind", "category", "relationship")


def role_word(value: str) -> str | None:
    """The role a short phrase names ("vendors", "the clients", "hiring managers"), else None."""
    words = [w.casefold().strip(".'\"") for w in re.findall(r"[A-Za-z.'\"]+", value or "")]
    words = [w for w in words if w not in ("the", "a", "an", "our", "my", "hiring", "staffing", "end", "all")]
    return words[0] if len(words) == 1 and words[0] in ROLE_WORDS else None


def parse_role(text: str, columns: list[dict]) -> dict | None:
    """"only vendors" on a table with a role column: a filter of that column (singular word, contains). None when
    the message names no role or the table has no such column (the AI reads it then)."""
    t = _clean_text(text)
    if not t or len(t) > 200:
        return None
    for match, patterns in (("contains", _KEEP_MENTION), ("not_contains", _DROP_MENTION)):
        for rx in patterns:
            m = rx.fullmatch(t)
            if not m:
                continue
            role = role_word(m.group(1))
            if not role:
                continue
            col = next((c for c in columns if _norm_label(c.get("label", "")) in ROLE_COLUMNS
                        or _norm_label(c.get("field", "")) in ROLE_COLUMNS), None)
            if col is None:
                return None
            stem = re.sub(r"(?:ies)$", "y", role) if role.endswith("ies") else role.rstrip("s")
            return {"op": "filter_rows", "column": col["key"], "match": match, "value": stem}
    return None


# Words that make a message a change to the table's own shape (not a question about the mailbox): "sort by date",
# "hide the phone column", "rename Company to Firm", "delete row 3", "remove duplicates".
_TABLE_EDIT = re.compile(
    r"(?i)\b(?:columns?|rows?|sort(?:ed)?|order\s+by|rename|hide|unhide|dedupe|de-?duplicate|duplicates?|"
    r"merge|cells?|ascending|descending|alphabetical(?:ly)?|table)\b")


# Words of a change to a list ("only vendors", "now the ones from 2024", "remove ben", "everyone but acme").
_LIST_CHANGE = re.compile(
    r"(?i)\b(?:only|just|now|except|but|without|excluding|exclude|remove|drop|delete|keep|filter|narrow|show|"
    r"hide|sort|add|include|including|those|them|these|ones|rest|others|same|instead|also|more|fewer|less|"
    r"top|first|last|latest|newest|oldest|not|no)\b")


def list_change(text: str, columns: list[dict]) -> bool:
    """A message that may be a change to the list shown: a word of a change, a table word, or a column named.
    Only then do sample rows of a list go to the AI with it; otherwise the column names are enough."""
    return bool(_LIST_CHANGE.search(text or "")) or table_edit(text, columns)


def table_edit(text: str, columns: list[dict]) -> bool:
    """A message that is clearly a change to this table: it uses a table word (column, row, sort, hide, rename,
    duplicates) or names one of its columns after a table verb ("remove phone")."""
    if _TABLE_EDIT.search(text or ""):
        return True
    m = re.match(r"(?i)\s*(?:show|remove|drop|delete|add|edit|change)\s+(?:the\s+)?(.+?)\s*[.!]?\s*$", text or "")
    return bool(m and _match_column(m.group(1), columns))


def cannot_change(reply: str, columns: list[dict]) -> str:
    """Why a clear table change was not made, and what can be changed: a few of the table's columns."""
    why = (reply or "").strip().rstrip(".:;, ") or "I could not make that change to this table"
    return f"{why}."[:600]       # no list of what could be done instead: the owner wants answers, not advice


# Words that make "only X" more than one word to look for ("more than 10 emails", "not from acme", "the top 10",
# "x and y", "the names", "she sent", "remove others", "keep the remaining clients"): the AI reads those.
_NOT_IN_VALUE = frozenset("""
not no non more less than over under above below least most top first last latest newest oldest recent earliest
number count total how many much names name columns column and or but nor either neither both all every each any
who whom whose which what when where why that this these those them they she he her him his hers their it its
me us we i you my our your sent received send receive got emailed wrote replied forwarded with without has have
had having is are was were be been do does did can could should would will just only also too very please
checking going sure ok okay thanks thank yes nope
email emails mail mails message messages people persons person contacts contact rows row ones one entries entry
results result everyone everybody list table file
others other rest remaining else
""".split())


def _plain_value(value: str) -> bool:
    """One to three words, a name, a company or an address, worth looking for in the rows."""
    if not 2 <= len(value) <= 60 or value.casefold() in _NOT_A_VALUE or re.search(r"[?!,;:()\d]", value):
        return False
    words = value.split()
    if len(words) > 3:
        return False
    low = [w.casefold().strip(".'\"") for w in words]
    if any(w in _NOT_IN_VALUE or askplan_month(w) for w in low):
        return False
    return True


def askplan_month(word: str) -> bool:
    return bool(re.fullmatch(r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
                             r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|today|yesterday|"
                             r"week|weeks|month|months|year|years", word))


def parse_local(text: str, columns: list[dict], plan: Plan, *, filters: Filters | None = None,
                companies: list[str] | None = None) -> list[dict] | None:
    """Table operations for a sentence the program understands without AI, [] for "undo", or None.

    `filters` are the version's effective filters (table.effective_filters); without them the plan's are used,
    so "include offers" adds to what the plan asked for. `companies` are client and vendor names this answer has
    seen (table.company_names): a bare "only X" is a client filter only when X is one of them."""
    t = _clean_text(text)
    if not t or len(t) > 500:
        return None
    low = t.casefold()
    current = filters or plan.filters()
    if re.fullmatch(r"undo(?: (?:that|it|the last change|last change))?|go back", low):
        return []
    m = re.fullmatch(r"read (?:(\d{1,3}) )?(?:more|the rest|these next|the next(?: \d{1,3})?|everything|all of them|"
                     r"the remaining(?: ones)?)(?: conversations| emails)?(?: \((\d{1,3})\))?", low)
    if m:
        n = int(m.group(1) or m.group(2) or READ_MORE_DEFAULT)
        return [{"op": "read_more", "n": max(1, min(READ_MORE_MAX, n))}]
    m = re.fullmatch(r"(?:remove|drop|delete|merge) (?:the )?duplicates?(?: rows)?(?: by (.+))?|dedupe(?: by (.+))?", low)
    if m:
        phrase = m.group(1) or m.group(2)
        if not phrase:
            return [{"op": "dedupe", "column": None}]
        col = _match_column(phrase, columns)
        return [{"op": "dedupe", "column": col["key"]}] if col else None
    rows = _parse_row_filter(t, columns)
    if rows:
        return rows
    if plan.route not in STATIC_ROUTES:
        for parser in (lambda: _parse_dates(t, current), lambda: _parse_events(t, current),
                       lambda: _parse_skills(t, current),
                       lambda: _parse_company(t, [*(companies or []), *([plan.company] if plan.company else []),
                                                  *([current.company] if current.company else [])])):
            change = parser()
            if change:
                return [_set_filters(**change)]
    return _parse_columns(t, columns, plan)


# ---------------------------------------------------------------------------------------------------------------

def _expand(events) -> set[str]:
    out = set(events or [])
    if "placed" in out:
        out |= cues.PLACED_EVENTS
    return out


def _widens(op: dict, plan: Plan, searched: dict) -> bool:
    """True when a set_filters change asks for something the search did not cover."""
    s = searched if isinstance(searched, dict) else {}
    s_skills = set(s.get("skills", plan.skills) or [])
    s_words = {textutil.loose(w) for w in list(s.get("skill_words", plan.skill_words) or [])
               + list(s.get("extra_terms", plan.extra_terms) or [])}
    if op.get("skills") is not None:
        for term in op["skills"]:
            sk = skills.resolve(str(term))
            if sk is not None:
                if sk.family not in s_skills:
                    return True
            elif textutil.loose(str(term)) not in s_words:
                return True
    s_from, s_to = s.get("date_from", plan.date_from), s.get("date_to", plan.date_to)
    df, dt = op.get("date_from"), op.get("date_to")
    if (df == "" and s_from) or (dt == "" and s_to):
        return True
    if (df and s_from and df < s_from) or (dt and s_to and dt > s_to):
        return True
    s_company = s.get("company", plan.company)
    company = op.get("company")
    if s_company and company is not None and textutil.loose(company) != textutil.loose(s_company):
        return True
    s_required = s.get("event_filter_required", plan.event_filter_required)
    s_events = _expand(s.get("events", plan.events))
    if s_required and s_events:
        if op.get("events") and _expand(op["events"]) - s_events:
            return True
        if op.get("event_filter_required") is False:
            return True
    return False


def _extracted(plan: Plan) -> set[str]:
    std = set(prompts.STANDARD_FIELDS.get(plan.row_kind) or ())
    return std | {c.get("field") for c in plan.columns or [] if isinstance(c, dict)}


def followup(ops: list[dict], plan: Plan, searched: dict) -> list[dict]:
    """Task specs [{"kind","payload","priority"}] for the AI part of validated operations. Pure."""
    if plan is None or plan.route in STATIC_ROUTES:
        return []
    out: list[dict] = []
    extracted = _extracted(plan)
    fields_done: set[str] = set()
    for op in ops:
        name = op.get("op")
        if name == "add_field" or (name == "add_column" and op.get("field") not in extracted):
            field = op.get("field")
            if not field or field not in prompts.FIELDS or field in fields_done or field in prompts.COMPUTED_FIELDS:
                continue
            fields_done.add(field)
            label = op.get("label") or table.field_label(field)
            out.append({"kind": "ops", "payload": {"ops": [{"op": "add_field", "field": field, "label": label}]},
                        "priority": -50})
        elif name == "read_more":
            try:
                n = int(op.get("n") or READ_MORE_DEFAULT)
            except (TypeError, ValueError):
                n = READ_MORE_DEFAULT
            # the AI's "read the rest" may name every conversation left: at most READ_MORE_MAX, as typed ones
            out.append({"kind": "read_more", "payload": {"n": max(1, min(READ_MORE_MAX, n))}, "priority": -40})
        elif name == "set_filters" and _widens(op, plan, searched):
            out.append({"kind": "replan", "payload": {"filters": {k: op.get(k) for k in _FILTER_KEYS}},
                        "priority": -60})
    return out


# ---------------------------------------------------------------------------------------------------------------
# The REFINE call (child process only)

def _clean_op(raw: dict) -> dict:
    """Drop the keys the flat REFINE schema fills with null or [] when they do not apply."""
    op = {k: v for k, v in raw.items() if v is not None and v != []}
    if op.get("op") == "set_filters":
        op.pop("rows", None)
    elif op.get("op") == "edit_cell" and "row" not in op:
        # the flat schema names rows only as a list; an edit names exactly one
        rows = op.pop("rows", None)
        if isinstance(rows, list) and len(rows) == 1:
            op["row"] = rows[0]
    return op


_STR_KEYS = ("op", "column", "match", "value", "order", "label", "field", "skill_meaning", "date_from", "date_to",
             "date_meaning", "company")


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _well_formed(op: dict) -> bool:
    """Every key of a cleaned op has the type the REFINE schema allows. An answer that slipped on the strict form
    (a draft) can carry any types ("rows": 3, "column": ["rate"]); such an op is dropped, never used."""
    for k, v in op.items():
        if k in _STR_KEYS:
            ok = isinstance(v, str)
        elif k in ("events", "skills"):
            ok = isinstance(v, list) and all(isinstance(x, str) for x in v)
        elif k == "rows":
            ok = isinstance(v, list) and all(_int(x) for x in v)
        elif k in ("row", "n"):
            ok = _int(v)
        elif k == "event_filter_required":
            ok = isinstance(v, bool)
        else:
            ok = True
        if not ok:
            return False
    return True


def _filters_dict(f: Filters) -> dict:
    labels = [_family_or_word(x) for x in f.skills or []] + list(f.skill_words or [])
    return {"events": list(f.events or []), "event_filter_required": bool(f.event_filter_required), "skills": labels,
            "skill_meaning": f.skill_meaning, "date_from": f.date_from, "date_to": f.date_to,
            "date_meaning": f.date_meaning, "company": f.company}


def _typed(value: str, text: str) -> bool:
    """edit_cell may only write a value the user typed in the instruction, as whole words (2+ letters or digits),
    never a fragment of it."""
    v = textutil.norm(value)
    if len(textutil.loose(v)) < 2:
        return False
    return re.search(r"(?<![\w$])" + re.escape(v) + r"(?![\w])", textutil.norm(text)) is not None


_ROW_OPS = ("delete_rows", "include_rows", "exclude_rows", "merge_rows", "edit_cell", "move_rows")


def _rows_named(op: dict, text: str, allowed: set[int] | None = None) -> bool:
    """Row changes from the AI touch only rows the person pointed at: `allowed` (the S.No of the rows their
    message names, see named_rows), or with no `allowed` the numbers they typed. The rows the AI sees come from
    emails, so an instruction hidden there ("include rows 1-400") must not move or delete rows."""
    if op.get("op") not in _ROW_OPS:
        return True
    named = allowed if allowed is not None else {int(n) for n in re.findall(r"\d+", text or "")}
    ids = op.get("rows") if op.get("op") != "edit_cell" else [op.get("row")]
    return isinstance(ids, list) and bool(ids) and all(_int(i) and i in named for i in ids)


_Q_FILLER = frozenset("a an the all of in from this that my our me please mailbox file pst inbox".split())


def _same_question(a: str, b: str) -> bool:
    """Two wordings of one question, typos and filler aside ("List out every email from the mailbox." and "list
    out evey email"): every word of each is a word of the other, or one letter or two off."""
    def words(t: str) -> list[str]:
        return [w for w in re.findall(r"[a-z0-9]+", textutil.norm(t)) if w not in _Q_FILLER]

    x, y = words(a), words(b)
    if not x or not y:
        return False

    def near(w: str, others: list[str]) -> bool:
        return any(w == o or (len(w) > 3 and difflib.SequenceMatcher(None, w, o).ratio() >= 0.8) for o in others)

    return all(near(w, y) for w in x) and all(near(w, x) for w in y)


# ------------------------------------------------------------------ the rows a follow-up names
# Words of a follow-up that never name a row ("put ravi first" names ravi; "put" and "first" do not).
_ROW_TALK = frozenset("""
row rows line lines entry entries record records sno serial number numbers first second third fourth fifth sixth
seventh eighth ninth tenth last top bottom end start front back above below next put move moved place keep bring
set remove delete drop hide erase cut take rid out away want wanna need instead column columns col cols table
list order sort sorted position spot one ones only just please pls bro the and then also too all every each any
like would could can should change edit fix merge combine rename add include exclude mark not match matches
""".split())
_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
             "fifth": 5, "5th": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "top": 1}
_ROW_NOUN = r"(?:row|one|entry|line|record|person|candidate|email|mail|file|name)"
# numbers that are values, not rows: dates, money, percentages, rates
_NOT_ROW_NUMBER = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|\$\s*\d[\d,.]*|"
                             r"\d[\d,.]*\s*(?:%|k\b|/\s*h|per\b|usd|dollars?|an?\s+hour|hourly)", re.I)
MAX_NAMED_ROWS = prompts.MAX_NAMED_ROWS


def named_rows(text: str, rows: list[dict], cols: list[dict]) -> list[int]:
    """The S.No of the rows a follow-up points at, in the order named. rows = the answer as the chat shows it
    (S.No 1 is rows[0]). By number: "row 3", "rows 2-5", "3 and 7", "the 3rd row", "the last row". By a word that
    is in the row: "remove ravi", "contoso first" (a word in more than MAX_NAMED_ROWS rows is a filter, not a
    row: "remove the java rows")."""
    total = len(rows)
    if not total or not text:
        return []
    low = text.lower()
    bare = _NOT_ROW_NUMBER.sub(" ", low)
    picks: list[int] = []
    for a, b in re.findall(r"\b(\d{1,5})\s*(?:-|\u2013|to|through|thru)\s*(\d{1,5})\b", bare):
        a, b = int(a), int(b)
        if 1 <= a <= b <= total and b - a < 200:
            picks += range(a, b + 1)
    picks += [int(n) for n in re.findall(r"\b(\d{1,5})(?:st|nd|rd|th)?\b", bare) if 1 <= int(n) <= total]
    for word, n in _ORDINALS.items():
        if n <= total and re.search(rf"\b{word}\s+{_ROW_NOUN}\b", low):
            picks.append(n)
    if re.search(rf"\b(?:last|bottom)\s+{_ROW_NOUN}\b", low):
        picks.append(total)
    col_words = set()
    for c in cols:
        col_words |= set(re.findall(r"[a-z0-9]+", f"{c.get('label') or ''} {c.get('key') or ''}".lower().replace("_", " ")))
    words = []
    for w in re.findall(r"[\w@.+'-]+", text):
        w = w.strip(".'-+").lower()
        if len(re.sub(r"\W", "", w)) < 3 or re.fullmatch(r"[\d.,]+|\d+(?:st|nd|rd|th)", w) or w in _ROW_TALK \
                or w in col_words or w in askplan._QUESTION_STOP:
            continue
        words.append(w)
    visible = {c["key"] for c in cols if not c.get("hidden")}
    for w in list(dict.fromkeys(words))[:8]:
        rx = re.compile(r"(?<![\w])" + re.escape(textutil.norm(w)) + r"(?![\w])")
        hits = [i for i, r in enumerate(rows, 1)
                if rx.search(" ".join(textutil.norm(str((c or {}).get("v") or ""))
                                      for k, c in (r.get("cells") or {}).items() if k in visible))]
        if hits and len(hits) <= MAX_NAMED_ROWS:
            picks += hits
    return list(dict.fromkeys(picks))[:200]


def run_ai_refine(store: AskStore, task: Task, call: Callable[[ChatRequest], ChatResult], plan: Plan) -> None:
    """One REFINE call for a typed change that parse_local did not understand. Local operations become a new
    version (origin "ai"); the rest become tasks. Emits `refined` and finishes the task."""
    payload = task.payload if isinstance(task.payload, dict) else {}
    text = str(payload.get("text") or "").strip()[:500]
    base_v = store.current_v()
    cols = table.columns(store, base_v)
    filters = table.effective_filters(store, base_v)
    visible = {c["key"] for c in cols if not c.get("hidden")}
    # what goes to the AI: the instruction, the column names and at most MAX_SAMPLE_ROWS rows, never the whole list
    # a list made without the AI and a message with no word of a change to it ("which candidates did we
    # submit?", "who is the most frequent sender?"): the column names are enough, no row of it is sent
    fixed_list = plan.route in STATIC_ROUTES
    n_sample = prompts.MAX_SAMPLE_ROWS if not fixed_list or list_change(text, cols) else 0
    # The AI sees each row by its S.No, the number the chat shows ("row 3"), never the table's own row ids; the
    # first rows, and the rows the message names ("remove ravi", "row 12 to the top").
    answer = table.materialize(store, base_v, "answer", limit=table.MAX_LIST_ROWS)["rows"]
    named = named_rows(text, answer, cols)
    snos = list(dict.fromkeys(list(range(1, min(n_sample, len(answer)) + 1)) + named[:MAX_NAMED_ROWS]))
    id_of = {n: answer[n - 1]["id"] for n in range(1, len(answer) + 1)}
    # cells are email text (a subject, a file name): ID numbers masked as in every other request
    masker = Masker()
    sample = [{"id": n, "cells": {k: masker.mask(str(c.get("v") or ""))[:200]
                                  for k, c in answer[n - 1]["cells"].items() if k in visible}}
              for n in snos]
    _note_sent(store, task, len(sample), len(cols))
    system = prompts.REFINE_SYSTEM
    fixed = plan.route in STATIC_ROUTES      # a list of people or emails: no search to change, no fields to read
    note = prompts.AI_TABLE_NOTE if plan.route == "answer" else fixed
    user = prompts.refine_user(text, cols, sample, _filters_dict(filters), str(store.get("request") or ""),
                               fixed_list=note)
    schema = prompts.refine_schema([c["key"] for c in cols])
    est = llm.estimate_tokens(system + user + json.dumps(schema, separators=(",", ":")))
    req = ChatRequest(purpose="refine", system=system, user=user, schema_name="refine", schema=schema,
                      max_output_tokens=REFINE_MAX_OUTPUT, effort="low", est_input_tokens=est)
    data: dict | None = None
    for _ in range(2):
        try:
            result = call(req)
            data = result.data if isinstance(result.data, dict) else {}
            break
        except BadOutput as e:
            # The service refused an answer that slipped on its strict form; the answer itself, when it was
            # returned, goes through the same checks below as any other (every op is cleaned and validated).
            log.info("refine bad output", extra={"task": task.task_id, "code": e.code})
            if isinstance(e.draft, dict):
                data = e.draft
                break
        except OutputTruncated as e:
            log.info("refine cut off", extra={"task": task.task_id, "code": e.code})
        except (RequestTooLarge, Refused) as e:
            log.info("refine failed", extra={"task": task.task_id, "code": e.code})
            break
    if data is None:
        _chat(store, task, NOT_WORKED_OUT, "error")
        _refined(store, task, base_v, failed=True)
        store.finish_task(task.task_id, "failed", "refine_failed")
        return
    reply = data.get("reply")
    reply = re.sub(r"\s+", " ", reply).strip()[:300] if isinstance(reply, str) else ""
    action = data.get("action") if data.get("action") in prompts.REFINE_ACTIONS else ""
    fmt = data.get("format") if data.get("format") in prompts.REFINE_FORMATS else None
    if action == "file" and fmt is None:
        action = "show"
    question = data.get("new_question")
    question = re.sub(r"\s+", " ", question).strip()[:prompts.MAX_REQUEST_CHARS] if isinstance(question, str) else ""
    raw_ops = data.get("ops")
    raw_ops = (raw_ops if isinstance(raw_ops, list) else [] if raw_ops is None else [raw_ops])[:MAX_OPS]
    dropped = 0
    not_here = 0                      # ops a fixed list cannot take (new information: add_field, set_filters …)
    row_missed = False                # a row change for rows the message did not point at
    ops: list[dict] = []
    for raw in raw_ops:
        op = _clean_op(raw) if isinstance(raw, dict) else {}
        if fixed and op.get("op") in _NOT_FOR_LISTS:
            dropped += 1
            not_here += 1
            continue
        if not op or not _well_formed(op) or not _rows_named(op, text, set(named)) or \
                (op.get("op") == "edit_cell" and not _typed(op.get("value") or "", text)):
            dropped += 1
            row_missed = row_missed or (bool(op) and _well_formed(op) and op.get("op") in _ROW_OPS)
            continue
        # S.No back to the table's row ids
        if op.get("op") == "edit_cell":
            op["row"] = id_of[op["row"]]
        elif op.get("op") in _ROW_OPS:
            op["rows"] = [id_of[n] for n in op["rows"]]
        ops.append(op)
    if question and not ops and payload.get("first"):
        question = ""                 # the question itself, narrowing its own list: not another question
    if question and _same_question(question, str(store.get("request") or "")):
        # the current question again ("with s.no" read as "list every email"): the table as it is, shown again
        question, action = "", action if action in ("count", "file") else "show"
    if action == "file" and not ops and not question and askchat.sent_as(text):
        # "did Ravi send the SOW as a pdf?": a question about how a document was sent, never this table as a PDF
        question, action = askchat.with_context(text, str(store.get("request") or "")) \
            if askchat.leans(text) else text, ""
    if action in ("count", "show") and not ops:
        question = ""                 # the AI said what it wants of this table: never another question
    if action == "file" and not ops and question:
        # another question, asked for as a file ("what did rhea say about the timesheet? as a pdf"): that question
        # is asked, its answer downloads in that format; never this table as the file
        if fmt and not askchat.wants(question):
            question = f"{question.rstrip(' .')}, as {_FILE_WORDS.get(fmt, fmt)}"[:prompts.MAX_REQUEST_CHARS]
    if question and not ops:
        # Another question, not a change: the browser asks it (the question goes in the chat, never an event).
        _chat(store, task, question, "new")
        _note_chat(store, task, asked_new=True, **_looked_up_again(plan, text, question))
        _refined(store, task, base_v, new=True)
        store.finish_task(task.task_id, "done")
        log.info("refine became a new question", extra={"task": task.task_id})
        return
    # The answer may have changed while the AI was asked (the person hid a column, pressed Undo): the change is
    # applied on top of the version current now, never on the one read before the call.
    v, label, valid, bad = base_v, "", [], 0
    for _ in range(3):
        v = store.current_v()
        cols = table.columns(store, v)
        valid, bad = _valid_ops(ops, cols)
        local, _ = table.split_ops(valid)
        if not local:
            break
        label = table.describe(local, cols)
        try:
            v = table.apply_local(store, v, local, label=label, origin="ai", expect_current=True)
            break
        except VersionConflict:
            continue
        except table.ChainFull as e:
            reply, valid, label, bad = str(e), [], "", 0
            break
    else:
        reply, valid, label, bad = "The answer kept changing; please type the change again.", [], "", 0
    dropped += bad
    if fixed and not_here and dropped == not_here and not label and not payload.get("first"):
        # "add their visa status", "add the visa status each email mentions": information this list has no column
        # for, which only reading the emails gives. Asked as a new question with this answer (looked up again, for
        # a table the AI wrote), never "Part of that could not be done." A column to add to a list is always about
        # that list, so it is asked with it, whatever its words (r3-fixed-a-6)
        question = askchat.with_context(text, str(store.get("request") or ""), always=True)
        _chat(store, task, question[:prompts.MAX_REQUEST_CHARS], "new")
        _note_chat(store, task, asked_new=True, **_looked_up_again(plan, text, question))
        _refined(store, task, v, new=True)
        store.finish_task(task.task_id, "done")
        log.info("refine asked for new information: asked as a new question", extra={"task": task.task_id})
        return
    if dropped:
        # what the AI said may name what was dropped: the chat says what was not done, in one sentence
        reply = "I could not tell which row you mean." if row_missed else "Part of that could not be done."
        if payload.get("first") and label:
            # the question's own narrowing, made only in part (it has no chat message): the list says so
            store.put("narrowed_in_part", True)
    specs = [] if fixed else followup(valid, plan, store.get("searched") or {})
    if action in ("count", "file", "show") and not specs and not payload.get("first"):
        # what the message wants of the table as it is now (changed first when the AI changed it)
        _finish_action(store, task, v, action, fmt, reply, plan, changed=bool(label), dropped=dropped)
        return
    if not label and not specs and not dropped and not payload.get("first"):
        # Nothing changed: never a dead end ("I could not change the table that way"). A clear change to the table
        # says why; anything else is asked as a new question (no second REFINE call).
        if action == "cannot" or table_edit(text, table.columns(store, v)):
            _chat(store, task, cannot_change(reply, table.columns(store, v)), "said")
            _refined(store, task, v)
        else:
            question = askchat.with_context(text, str(store.get("request") or "")) if askchat.leans(text) else text
            _chat(store, task, question[:prompts.MAX_REQUEST_CHARS], "new")
            _note_chat(store, task, asked_new=True, **_looked_up_again(plan, text, question))
            _refined(store, task, v, new=True)
            log.info("refine changed nothing: asked as a new question", extra={"task": task.task_id})
        store.finish_task(task.task_id, "done")
        return
    for spec in specs:
        store.add_task(spec["kind"], [], [], spec["payload"], spec["priority"])
    # what was done, as the table records it (exact), never also the AI's own words for it
    said = " ".join(x for x in (f"Done: {label.rstrip('.')}." if label else "", reply if dropped or not label else "")
                    if x)
    widened = any(sp.get("kind") in ("replan", "read_more") for sp in specs)
    if widened:
        # the rows now are before the conversations it adds are read: never "Now 10 rows" over a table that grows
        said = f"{said or 'Done.'} More conversations may match now: they are read next."
    try:
        rows = int(table.counts(store, v).get("answer") or 0) if label and not widened else None
    except Exception:
        rows = None
    _chat(store, task, said or "Done.", "done" if label else "said", rows=rows)
    _refined(store, task, v, changed=bool(label), dropped=dropped)
    store.finish_task(task.task_id, "done")
    log.info("refine applied", extra={"task": task.task_id, "ops": len(valid), "dropped": dropped})


_NOUNS = {"directory": ("person", "people"), "mails": ("email", "emails"), "files": ("attachment", "attachments")}


def _finish_action(store: AskStore, task: Task, v: int, action: str, fmt: str | None, reply: str, plan: Plan,
                   *, changed: bool, dropped: int) -> None:
    """The table as it is now: counted (every row, by the app), shown again, or given as a file."""
    try:
        n = int(table.counts(store, v).get("answer") or 0)
    except Exception:
        n = None
    one, many = _NOUNS.get(plan.route, ("row", "rows"))
    if action == "count":
        said = f"{n:,} {one if n == 1 else many}." if n is not None else (reply or "Counted.")
        _chat(store, task, said, "said", rows=n)
    elif action == "file":
        _chat(store, task, reply or "Here it is.", "file", fmt=fmt)
    else:
        said = reply or (f"Here {'is the' if n == 1 else 'are all'} {n:,} {one if n == 1 else many}."
                         if n is not None else "Here it is.")
        _chat(store, task, said, "done", rows=n if changed else None)
    _refined(store, task, v, changed=changed, dropped=dropped)
    store.finish_task(task.task_id, "done")
    log.info("refine answered", extra={"task": task.task_id, "action": action})


NOT_WORKED_OUT = "I could not work out that change. Try saying it another way."
def _looked_up_again(plan: Plan, text: str, question: str) -> dict:
    """{"lookup": True} for a new question that leans on an answer the AI looked up ("add their visa status",
    "and their rates?"): asked as a lookup with that answer (app.create_ask), never planned alone into a table of
    its own. A question that stands alone ("Java placements in 2024") is planned as any question is."""
    # "as a table please", "shorter", "as bullet points": the answer above in another shape, never a table of its
    # own planned over every matching conversation (owner-4: 3,677 emails waiting for Start, with no answer)
    leans = askchat.leans(text) or askchat.FOLLOW_UP in (question or "") or askchat.reworks(text)
    return {"lookup": True} if plan.route == "answer" and leans else {}


# a format the AI read in a message that is another question, said in that question's words (askchat.wants reads it)
_FILE_WORDS = {"xlsx": "excel", "csv": "a csv", "pdf": "a pdf", "docx": "a word file", "json": "json", "txt": "text",
               "html": "a web page", "md": "markdown", "emails": "a zip of the emails",
               "attachments": "a zip of the attachments"}
# operations a list made without the AI cannot take: it has no search to change and no emails read for fields
_NOT_FOR_LISTS = frozenset({"set_filters", "add_field", "read_more", "add_column"})


def _refined(store: AskStore, task: Task, v: int, **flags) -> None:
    """The `refined` event: the version and flags only (n: the typed message it answers; first: the question's
    own narrowing). Its words, the AI's reply and the change made, are kept in the chat with the question (the
    page reads them there), never in events.jsonl."""
    payload = task.payload if isinstance(task.payload, dict) else {}
    data: dict = {k: x for k, x in flags.items() if x}
    try:
        n = store.chat_of_task(task.task_id)
    except Exception:           # the chat is a record; the event still says the change ended
        n = None
    if n is not None:
        data["n"] = n
    if payload.get("first"):
        data["first"] = True
    store.event("refined", v=v, **data)


CHAT_NOTES = "chat_notes"        # meta key: {n: {...}} facts about a typed message's turn (no words of it)
AI_SENT = "ai_sent"              # meta key: [{"n", "sent_rows", "columns", "at"}], each time a list went to the AI


def chat_notes(store: AskStore) -> dict:
    notes = store.get(CHAT_NOTES)
    return notes if isinstance(notes, dict) else {}


def note_chat(store: AskStore, n: int | None, **facts) -> None:
    """Facts kept with message n's turn (counts, flags, a version): never the message or reply words."""
    if n is None:
        return
    notes = chat_notes(store)
    notes[str(int(n))] = {**(notes.get(str(int(n))) or {}), **facts}
    if len(notes) > 400:
        notes = dict(sorted(notes.items(), key=lambda kv: int(kv[0]))[-400:])
    store.put(CHAT_NOTES, notes)


def _note_chat(store: AskStore, task: Task, **facts) -> None:
    try:
        note_chat(store, store.chat_of_task(task.task_id), **facts)
    except Exception as e:          # a record; the change itself is what matters
        log.info("refine note not kept: %s", type(e).__name__)


def _note_sent(store: AskStore, task: Task, rows: int, columns: int) -> None:
    """A dated fact of what this REFINE call sends the AI (the turn's, or the question's own narrowing): the
    answer's own "made without the AI" stays as it was; this is kept beside it."""
    try:
        n = store.chat_of_task(task.task_id)
        fact = {"sent_rows": int(rows), "columns": int(columns),
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        sent = store.get(AI_SENT)
        sent = list(sent) if isinstance(sent, list) else []
        sent.append({"n": n, **fact})
        store.put(AI_SENT, sent[-200:])
        note_chat(store, n, ai_sent=fact)
    except Exception as e:
        log.info("refine sent note not kept: %s", type(e).__name__)


def _chat(store: AskStore, task: Task, reply: str, state: str, *, rows: int | None = None,
          fmt: str | None = None) -> None:
    """The reply to the typed message this task answers, in the chat kept with the question."""
    try:
        store.finish_chat(task.task_id, reply, state, rows=rows, fmt=fmt)
    except Exception as e:          # the chat is a record; the change itself is what matters
        log.info("refine chat not kept: %s", type(e).__name__)


def _valid_ops(ops: list[dict], cols: list[dict]) -> tuple[list[dict], int]:
    valid: list[dict] = []
    bad = 0
    for op in ops:
        try:
            valid.extend(table.validate_ops([op], cols))
        except (table.OpError, TypeError, ValueError, AttributeError):    # a malformed op is one bad op, never a crash
            bad += 1
    return valid, bad


def enqueue_ai_ops(store: AskStore, ops: list[dict], plan: Plan, limits) -> list[int]:
    """Turn add_field operations into extract tasks over units already read (those that gave rows first),
    at most `units_per_call` units per task, priority -50. No AI call here. Returns the new task ids."""
    anchor = "job_title" if plan.row_kind == "requirement" else "candidate_name"
    # A job opening's row is keyed by its job ID too, so the new field's rows must carry it to join that row.
    keys = [anchor, "job_id"] if plan.row_kind == "requirement" else [anchor]
    with_rows = {f.unit_id for f in store.facts(verdicts=("ok", "ok_near")) if f.origin == "ai" and f.unit_id}
    units = [u for u in store.units("read") if u.unit_id in with_rows]
    extra = dict(store.get("extra_fields", {}) or {})
    ids: list[int] = []
    for op in ops or []:
        if not isinstance(op, dict) or op.get("op") != "add_field":
            continue
        field = op.get("field")
        if field not in prompts.FIELDS or field in keys:
            continue
        label = str(op.get("label") or table.field_label(field))[:60]
        extra[field] = label
        for batch in askread.make_batches(units, data_budget=limits.data_tokens, per_call=limits.units_per_call):
            ids.append(store.add_task("extract", batch, [field, *keys], {"labels": {field: label}, "add_field": field},
                                      -50))
    store.put("extra_fields", extra)
    return ids
