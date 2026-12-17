"""The answer table, built by code from verified facts (no AI).

rebuild() turns facts into rows and review entries; it does not depend on any filter. materialize() composes the
rows of one version at read time: it applies the version's filters (which group of facts wins, which tab a row is
in), then replays the version's table operations. Every cell keeps its sources.

Cell, as composed here (never stored):
    {"v": display text, "norm": sortable form,
     "src": [{"fact_id": n} | {"item_id": n} | {"item_id": n, "email_date": true} | {"edited": true}],
     "also": [fact_id, ...], "flag": "ok|changed|from_other|from_email|start_date|edited|missing|pending|included"}
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
import threading
from collections import Counter, OrderedDict
from dataclasses import asdict
from datetime import date

from . import cues, skills, textutil, verify
from .askstore import Filters, Plan, ReviewEntry, Row, is_static

LOCAL_OPS = ("filter_rows", "sort", "hide_column", "show_column", "rename_column", "delete_rows", "include_rows",
             "exclude_rows", "edit_cell", "dedupe", "merge_rows", "add_column", "set_filters", "move_rows",
             "move_column")
AI_OPS = ("add_field", "read_more")
COLUMN_OPS = frozenset({"hide_column", "show_column", "rename_column", "add_column", "move_column"})
# Where move_rows puts its rows, and move_column its column: "first", "last", or (columns only) "before:<key>" or
# "after:<key>", next to another column.
_PLACES = ("first", "last")
MAX_OPS = 20
MAX_LIST_ROWS = 20000     # the most rows a follow-up looks through to find the rows it names
# Every read replays every change of the version's chain, so the chain is bounded (spec 4.4.3 performance).
MAX_VERSIONS = 200
MAX_CHAIN_OPS = 400
TOO_MANY_CHANGES = "Too many changes on this answer. Undo some, or ask the question again."
MATCHES = ("contains", "equals", "not_contains", "empty", "not_empty", "before", "after", "gte", "lte")
# filter_rows on ANY_COLUMN keeps (or drops) the rows that mention a word in any of their cells: "only people from
# bluepeak" on a list of people, where the word may be in the company, the address or the name.
ANY_COLUMN = "*"
TABS = ("answer", "review", "outside", "unread")

NOT_STATED = "Not stated"
READING = "Reading…"
# the empty cells of a column waiting for Start (its tasks held): nothing is read for it until Start is pressed;
# held by Stop after Start, until Continue
WAITING = "Waiting for Start"
NOT_READ_YET = "Not read yet"
MULTI_FIELDS = frozenset({"candidate_email", "candidate_phone"})
CHANGE_FIELDS = ("start_date", "end_date", "rate", "rate_terms")
DATE_FIELDS = frozenset({"event_date", "start_date", "end_date", "first_seen", "last_seen", "email_date",
                         "last_email"})
SAME_EVENT_DAYS = 45       # two dates for one event type this close together are one event that changed

EVENT_LABELS = {"requirement": "Requirement", "submitted": "Submitted", "interview": "Interview", "offer": "Offer",
                "offer_accepted": "Offer accepted", "placed": "Placed", "working": "Working (timesheet or invoice)",
                "start": "Started", "end": "Ended",
                "rejected": "Rejected", "withdrawn": "Withdrawn", "other": "Other"}
EVENT_NOUNS = {"requirement": "requirement", "submitted": "submission", "interview": "interview", "offer": "offer",
               "offer_accepted": "accepted offer", "placed": "placement", "working": "timesheet or invoice",
               "start": "start", "end": "end date",
               "rejected": "rejection", "withdrawn": "withdrawal", "other": "event"}
CHECK_LABELS = {"ok": "Verified", "ok_near": "Verified (next paragraph)", "ok_email": "Verified (same email)",
                "ok_read": "Read by the app from the email's sentence", "header": "From the email header",
                "resume": "From the resume", "subject": "From the submission subject", "edited": "Edited by you",
                "mailbox": "From this person's own emails", "also": "Also seen", "tracker": "From the tracker sheet"}
_FIELD_LABELS_FALLBACK = {"candidate_name": "Candidate", "candidate_email": "Email", "candidate_phone": "Phone",
                          "technology": "Technology", "job_title": "Job title", "event": "Event",
                          "event_date": "Event date", "start_date": "Start date", "end_date": "End date",
                          "vendor": "Vendor", "prime_vendor": "Prime vendor",
                          "implementation_partner": "Implementation partner", "end_client": "End client",
                          "recruiter_name": "Recruiter", "recruiter_email": "Recruiter email",
                          "vendor_contact_name": "Vendor contact", "vendor_contact_email": "Vendor contact email",
                          "rate": "Rate", "rate_terms": "Rate terms", "location": "Location",
                          "work_authorization": "Work authorization", "job_id": "Job ID",
                          "last_email": "Latest email", "note": "Note"}


class ChainFull(ValueError):
    """The ask's chain of changes is as long as it may get: every change is replayed on every read."""


class OpError(ValueError):
    """A table operation that cannot be applied. The message is plain English for the user."""


# ---------------------------------------------------------------------------------------------------------------
# Small helpers

def _fields_known() -> tuple[str, ...]:
    from . import prompts
    return tuple(prompts.FIELDS)


def field_label(field: str) -> str:
    try:
        from . import prompts
        label = prompts.FIELD_LABELS.get(field)
    except ImportError:
        label = None
    return label or _FIELD_LABELS_FALLBACK.get(field) or field.replace("_", " ").capitalize()


def _iso(s: str | None) -> str | None:
    """s when it is a full ISO date (YYYY-MM-DD), else None."""
    if not s or len(s) < 10:
        return None
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        return None


def _short_date(iso: str | None) -> str:
    """'2024-02-02' -> 'Feb 2, 2024'."""
    d = _iso(iso)
    if not d:
        return iso or "unknown date"
    dd = date.fromisoformat(d)
    return f"{dd:%b} {dd.day}, {dd.year}"


def _rate_key(value: str) -> tuple:
    amount, unit = verify._money(value or "")
    return (amount, unit) if amount is not None else (textutil.loose(value),)


def _change_key(field: str, value: str, norm: str):
    if field in ("start_date", "end_date", "event_date"):
        return _iso(norm) or textutil.loose(value)
    if field == "rate":
        return _rate_key(value)
    return textutil.loose(value)


def _family_label(family: str) -> str:
    for s in skills.TAXONOMY:
        if s.family == family:
            return s.label
    return family


def _cell(v: str, norm, src: list, flag: str, also: list | None = None) -> dict:
    return {"v": v, "norm": norm, "src": src, "also": also or [], "flag": flag}


def _missing(pending: bool | str) -> dict:
    """An empty cell: "Not stated", or one not read yet ("pending"): "Reading…", or "Waiting for Start" for a
    column held for Start (pending == "held")."""
    if pending in ("held", "stopped"):
        return _cell(WAITING if pending == "held" else NOT_READ_YET, None, [], "pending")
    return _cell(READING if pending else NOT_STATED, None, [], "pending" if pending else "missing")


def _store_key(store):
    d = getattr(store, "ask_dir", None) or getattr(store, "dir", None)
    return str(d) if d is not None else None


# ---------------------------------------------------------------------------------------------------------------
# rebuild: facts -> rows and review entries (filter-independent)

class _Group:
    __slots__ = ("grp", "conv", "unit_id", "item_id", "email_date", "about", "row_key", "event", "event_rank",
                 "event_date", "event_fact", "start_date", "fields", "items", "emails", "phones", "first_fact",
                 "date_said")

    def __init__(self, grp: str):
        self.grp = grp
        self.conv = ""
        self.unit_id = ""
        self.item_id = None
        self.email_date = ""
        self.about = ""
        self.row_key = ""
        self.event = None
        self.event_rank = -1
        self.event_date = None
        self.event_fact = None
        self.start_date = None
        self.fields: dict[str, list[list]] = {}
        self.items: set[int] = set()
        self.emails: set[str] = set()
        self.phones: set[str] = set()
        self.first_fact = 0
        self.date_said = False

    def as_info(self) -> dict:
        return {"grp": self.grp, "conv": self.conv, "unit_id": self.unit_id, "item_id": self.item_id,
                "email_date": self.email_date, "about": self.about, "row_key": self.row_key, "event": self.event,
                "event_rank": self.event_rank, "event_date": self.event_date, "event_fact": self.event_fact,
                "start_date": self.start_date, "fields": self.fields, "date_said": self.date_said}


class _UF:
    """Union-find over groups that keeps, per root, the emails, phones and conversations of its members."""

    def __init__(self, groups: list[_Group]):
        self.p = list(range(len(groups)))
        self.emails = [set(g.emails) for g in groups]
        self.phones = [set(g.phones) for g in groups]
        self.convs = [{g.conv} for g in groups]
        self.keys = [{g.row_key} if g.row_key else set() for g in groups]

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int) -> int:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return ra
        keep, gone = (ra, rb) if ra < rb else (rb, ra)
        self.p[gone] = keep
        self.emails[keep] |= self.emails[gone]
        self.phones[keep] |= self.phones[gone]
        self.convs[keep] |= self.convs[gone]
        self.keys[keep] |= self.keys[gone]
        return keep

    def contacts(self, x: int) -> tuple[set, set]:
        r = self.find(x)
        return self.emails[r], self.phones[r]


def _is_directory(store, plan: Plan | None) -> bool:
    """Rows stored whole as ready cells (a directory, a list of emails, a written answer's emails), never
    rebuilt from facts."""
    return is_static(store, plan)


def rebuild(store) -> int:
    """Rebuild every row and review entry from the stored facts; returns the new rows_rev."""
    plan = store.plan()
    if plan is None or _is_directory(store, plan):
        return int(store.get("rows_rev", 0) or 0)
    kind = plan.row_kind or "candidate"
    anchor_field = "job_title" if kind == "requirement" else "candidate_name"
    facts = store.facts()
    units = {u.unit_id: u for u in store.units()}
    item_conv: dict[int, str] = {}
    for u in units.values():
        for i in u.item_ids or []:
            item_conv.setdefault(i, u.conv)

    groups: dict[str, _Group] = {}
    unverified: dict[str, list] = {}
    code: list = []
    header: list = []
    verified: dict[str, list] = {}
    for f in facts:
        if f.origin == "ai":
            if f.verdict in verify.VERIFIED:
                verified.setdefault(f.grp, []).append(f)
            else:
                unverified.setdefault(f.grp, []).append(f)
        elif f.verdict == "ok" and f.origin in ("header", "tracker"):
            header.append(f)
        elif f.verdict == "ok" and f.origin in ("resume", "subject", "mailbox"):
            code.append(f)
    for grp, fs in verified.items():
        # A group is one event in one conversation: a value from another conversation (verify refuses those;
        # this guards facts stored before it did) goes to Needs review instead of joining the row.
        home = _fact_conv(_anchor_of(fs, anchor_field), units, item_conv)
        for f in fs:
            conv = _fact_conv(f, units, item_conv)
            if home and conv and conv != home:
                f.verdict, f.note = "far", "from another conversation"
                unverified.setdefault(grp, []).append(f)
            else:
                _add_to_group(groups.setdefault(grp, _Group(grp)), f, anchor_field)
    for g in groups.values():
        _own_date(g)
    # Two readings of one email can give the same event twice, one with its date: the undated one is then not
    # "an event the email states no date for" (it must not show the sent date as if the email gave none).
    said = {(g.row_key, g.item_id, g.event) for g in groups.values() if g.fields.get("event_date")}
    for g in groups.values():
        g.date_said = not g.fields.get("event_date") and (g.row_key, g.item_id, g.event) in said

    need = {g.item_id for g in groups.values() if g.item_id is not None}
    metas = store.items_meta(sorted(need)) if need else {}
    tz = textutil.tz_minutes(store.get("tz_min"))
    for g in groups.values():
        unit = units.get(g.unit_id)
        g.conv = unit.conv if unit else (item_conv.get(g.item_id) or f"unit:{g.unit_id}")
        meta = metas.get(g.item_id)
        # The day the user's calendar shows for the email (an evening email in New York is not the UTC next day).
        g.email_date = textutil.email_day(meta.date, tz) if meta else ""
    by_key: dict[str, list[_Group]] = {}
    for g in groups.values():
        by_key.setdefault(g.row_key, []).append(g)
    for f in header:
        if f.field in MULTI_FIELDS:
            for g in by_key.get(f.row_key, []):
                if f.item_id in g.items:
                    (g.emails if f.field == "candidate_email" else g.phones).add(f.value_norm)
    for f in code:
        # A resume sent in a conversation gives that person's email and phone to the rows about the same name in
        # that conversation: a person with no address in the AI's rows is still told apart from a namesake.
        if f.origin == "resume" and f.field in MULTI_FIELDS and f.value_norm:
            conv = item_conv.get(f.item_id)
            for g in by_key.get(f.row_key, []) if conv else []:
                if g.conv == conv:
                    (g.emails if f.field == "candidate_email" else g.phones).add(f.value_norm)

    ordered = sorted(groups.values(), key=lambda g: g.first_fact)
    review: list[ReviewEntry] = []
    split: list[tuple[str, str]] = []
    clashes: list[tuple[str, str, str, str]] = []
    if kind == "requirement":
        row_groups = _requirement_rows(ordered)
        code_by_identity: dict[int, list] = {}
    else:
        identities, split, clashes, kin = _identities(ordered, namesakes(store))
        row_groups = _identity_rows(kind, identities, kin)
        code_by_identity = _attach_code(code + header, identities)
    rows = _assign_rows(store, kind, row_groups, code_by_identity)
    grp_row = {g["grp"]: r.row_id for r in rows for g in r.info["groups"]}
    for grp, about in split:
        review.append(ReviewEntry(row_id=grp_row.get(grp), about=about, field="candidate_name", value=about,
                                  verdict="possible_duplicate", fact_id=None,
                                  reason=f"Possibly 2 people named {about}"))
    seen_clash: set[tuple[str, str, str]] = set()
    for grp, about, other, contact in clashes:
        if (min(about, other), max(about, other), contact) in seen_clash:
            continue
        seen_clash.add((min(about, other), max(about, other), contact))
        field = "candidate_email" if "@" in contact else "candidate_phone"
        review.append(ReviewEntry(row_id=grp_row.get(grp), about=about, field=field, value=contact,
                                  verdict="shared_contact", fact_id=None,
                                  reason=f"The same {'email' if field == 'candidate_email' else 'phone'} is given "
                                         f"for {about} and {other}; kept as 2 rows"))
    review.extend(_unverified_entries(unverified, grp_row, anchor_field, *_known_values(rows)))
    for r in rows:
        review.extend(_changed_entries(r))
    for note in store.get("batch_notes", []) or []:
        if isinstance(note, dict) and note.get("reason"):
            review.append(ReviewEntry(row_id=None, about=str(note.get("about") or ""), field="", value="",
                                      verdict="note", fact_id=None, reason=str(note["reason"])))
    return store.replace_rows(rows, review)


def _anchor_of(fs: list, anchor_field: str):
    return next((f for f in fs if f.field == anchor_field and textutil.loose(f.value) == textutil.loose(f.about)),
                fs[0])


def _fact_conv(f, units: dict, item_conv: dict[int, str]) -> str:
    unit = units.get(f.unit_id)
    return unit.conv if unit else item_conv.get(f.item_id, "")


def _add_to_group(g: _Group, f, anchor_field: str) -> None:
    if verify.is_sent_date(f) or (f.field == "event_date" and not _iso(f.value_norm)):
        # Only the date the email was sent, or words that are no date ("soon", "TBD"): the group keeps its email
        # date for that (spec 4.4.3 date filter); an Event date cell never shows anything but a date.
        return
    if not g.first_fact or f.fact_id < g.first_fact:
        g.first_fact = f.fact_id
    g.about = g.about or f.about
    g.row_key = g.row_key or f.row_key
    g.fields.setdefault(f.field, []).append([f.fact_id, f.value, f.value_norm, f.item_id])
    if f.item_id is not None:
        g.items.add(f.item_id)
    is_anchor = f.field == anchor_field and textutil.loose(f.value) == textutil.loose(f.about)
    if is_anchor or not g.unit_id:
        g.unit_id = f.unit_id or g.unit_id
        g.item_id = f.item_id if f.item_id is not None else g.item_id
    if f.field == "event":
        rank = cues.EVENT_RANK.get(f.value_norm, -1)
        if rank > g.event_rank:
            g.event, g.event_rank, g.event_fact = f.value_norm, rank, f.fact_id
            if f.item_id is not None:
                g.item_id = f.item_id
    elif f.field == "event_date" and g.event_date is None:
        g.event_date = _iso(f.value_norm)
    elif f.field == "start_date" and g.start_date is None:
        g.start_date = _iso(f.value_norm)
    elif f.field == "candidate_email":
        g.emails.add(f.value_norm)
    elif f.field == "candidate_phone":
        g.phones.add(f.value_norm)


EVENT_DATE_FIELD = {"start": "start_date", "end": "end_date"}   # events whose date has a field of its own


def _own_date(g: _Group) -> None:
    """A start (or an end) whose email states no event date still states its date as the start (end) date
    ("has joined Northwind Bank on 03/11/2024"): that is the event's date."""
    own = EVENT_DATE_FIELD.get(g.event or "")
    dated = [list(x) for x in g.fields.get(own or "", []) if _iso(x[2])]
    if own and not g.fields.get("event_date") and dated:
        g.fields["event_date"] = dated
        g.event_date = _iso(dated[0][2])


def _requirement_rows(groups: list[_Group]) -> list[tuple[list[str], list[_Group], dict, None]]:
    """One row per job opening: conversation + job ID. A group with no job ID (a later email, or a column added
    afterwards) joins its conversation's only opening, or the one with the same job title."""
    def first(g: _Group, field: str) -> str:
        return next((textutil.loose(value) for _fid, value, _norm, _ in g.fields.get(field, [])), "")

    rows: dict[str, list[_Group]] = {}
    loose_ones: list[_Group] = []
    for g in groups:
        job = first(g, "job_id")
        if job:
            rows.setdefault(f"r:{g.conv}|{job}", []).append(g)
        else:
            loose_ones.append(g)
    for g in loose_ones:
        same_conv = [k for k in rows if k.startswith(f"r:{g.conv}|") and k != f"r:{g.conv}|"]
        title = first(g, "job_title") or textutil.loose(g.about)
        if len(same_conv) > 1:
            same_conv = [k for k in same_conv if any(title and first(x, "job_title") == title for x in rows[k])]
        rows.setdefault(same_conv[0] if len(same_conv) == 1 else f"r:{g.conv}|", []).append(g)
    return [([key], gs, {"names": sorted({g.about for g in gs}), "emails": [], "phones": [], "keys": []}, None)
            for key, gs in rows.items()]


def _compatible(a: tuple[set, set], b: tuple[set, set]) -> bool:
    (ae, ap), (be, bp) = a, b
    if ae and be and not ae & be:
        return False
    if ap and bp and not ap & bp:
        return False
    return True


def names_fit(a: str, b: str) -> bool:
    """Can two name keys be one person? Equal, or every word of the shorter name matches a word of the longer
    one: the same word, an initial ("nikhil v"), or a short form of 3+ letters ("kumar", "kumarasamy")."""
    if not a or not b or a == b:
        return True
    ta, tb = a.split(), b.split()
    short, pool = (ta, list(tb)) if len(ta) <= len(tb) else (tb, list(ta))
    for t in short:
        m = next((x for x in pool if _word_fits(t, x)), None)
        if m is None:
            return False
        pool.remove(m)
    return True


def _word_fits(a: str, b: str) -> bool:
    if a == b:
        return True
    lo, hi = (a, b) if len(a) <= len(b) else (b, a)
    return hi.startswith(lo) and (len(lo) == 1 or len(lo) >= 3)


def namesakes(store) -> frozenset[str]:
    """Name keys the pre-index found shared by two or more people (recorded by the ask job as it builds units)."""
    try:
        return frozenset(str(k) for k in store.get("namesakes", []) or [] if k)
    except (sqlite3.Error, TypeError):
        return frozenset()


def _identities(groups: list[_Group], namesakes: frozenset[str] = frozenset()) -> tuple[
        list[list[_Group]], list[tuple[str, str]], list[tuple[str, str, str, str]], dict[int, int]]:
    """Union-find over groups: a shared verified email or phone joins groups whose names can be one person; the
    same name joins too, unless both sides carry emails (or both phones) and none are shared. A name in
    `namesakes` (the mailbox holds two or more people by that name) joins a mention by name only to the person
    found in its conversation, even when only one of them appears in these rows. Returns the identities; for
    each name shared by two or more people where some mentions could not be placed, (grp of those mentions,
    name); for one email or phone given for two different names, (grp, name, other name, the email or
    phone): those stay apart, because one wrong address must never fold candidates together; and, for mentions
    by name only left apart while one person of that name gives contacts in these rows, identity -> that
    person's identity ("kin": the same job's skill may be read from the kin's emails, see _skill_evidence)."""
    uf = _UF(groups)
    by_contact: dict[str, list[int]] = {}
    clashes: list[tuple[str, str, str, str]] = []
    for i, g in enumerate(groups):
        for c in sorted([f"e:{e}" for e in g.emails] + [f"p:{p}" for p in g.phones]):
            holders = by_contact.setdefault(c, [])
            fit = next((j for j in holders if all(names_fit(k, g.row_key) for k in uf.keys[uf.find(j)])), None)
            if fit is not None:
                uf.union(fit, i)
                continue
            if holders and not any(uf.find(j) == uf.find(i) for j in holders):
                other = groups[holders[0]]
                clashes.append((g.grp, g.about, other.about, c[2:]))
            holders.append(i)
    by_key: dict[str, list[int]] = {}
    for i, g in enumerate(groups):
        by_key.setdefault(g.row_key, []).append(i)
    split: list[tuple[str, str]] = []
    pairs: list[tuple[int, int]] = []
    for key in sorted(by_key):
        if not key:
            continue
        roots = sorted({uf.find(i) for i in by_key[key]})
        strong = [r for r in roots if any(uf.contacts(r))]
        weak = [r for r in roots if not any(uf.contacts(r))]
        merged: list[int] = []
        for r in strong:
            for k, m in enumerate(merged):
                if _compatible(uf.contacts(m), uf.contacts(r)):
                    merged[k] = uf.union(m, r)
                    break
            else:
                merged.append(r)
        merged = sorted({uf.find(m) for m in merged})
        if len(merged) == 0 or (len(merged) == 1 and key not in namesakes):
            for r in weak:
                uf.union(merged[0] if merged else weak[0], r)
            continue
        # Two or more people share this name: a name-only group joins the one found in its conversation.
        # (merged can hold one person here: the others by that name gave no row in this answer.)
        leftovers = []
        for r in weak:
            hits = sorted({uf.find(m) for m in merged if uf.convs[uf.find(m)] & uf.convs[uf.find(r)]})
            if len(hits) == 1:
                uf.union(hits[0], r)
            else:
                leftovers.append(r)
        if leftovers:
            for r in leftovers[1:]:
                uf.union(leftovers[0], r)
            first = min(i for i in by_key[key] if uf.find(i) == uf.find(leftovers[0]))
            split.append((groups[first].grp, groups[first].about))
            if len(merged) == 1:
                pairs.append((leftovers[0], merged[0]))
    members: dict[int, list[int]] = {}
    for i in range(len(groups)):
        members.setdefault(uf.find(i), []).append(i)
    order = sorted(members)
    index = {root: n for n, root in enumerate(order)}
    kin = {index[uf.find(a)]: index[uf.find(b)] for a, b in pairs if uf.find(a) != uf.find(b)}
    return [[groups[i] for i in sorted(members[r])] for r in order], split, clashes, kin


def _identity_info(gs: list[_Group]) -> dict:
    names = Counter(g.about for g in gs if g.about)
    newest: dict[str, str] = {}
    fids: dict[str, list[int]] = {}
    for g in gs:
        if g.about:
            newest[g.about] = max(newest.get(g.about, ""), g.email_date or "")
            fids.setdefault(g.about, []).extend(x[0] for x in g.fields.get("candidate_name", []))
    # The person's usual spelling, chosen as a candidate row chooses it (most often written, then newest).
    usual = max(names, key=lambda a: (names[a], newest[a])) if names else ""
    # The verified emails and phones of the identity by conversation, with their facts: an event or person_event
    # row holds only some groups of its conversation (the submission that states the email is another row).
    contacts: dict[str, dict[str, list]] = {}
    for g in sorted(gs, key=lambda g: g.first_fact):
        for fld in sorted(MULTI_FIELDS):
            for x in g.fields.get(fld, []):
                contacts.setdefault(g.conv, {}).setdefault(fld, []).append(x)
    return {"names": [n for n, _ in names.most_common()],
            "name": {"v": usual, "fids": fids.get(usual, [])[:5]} if usual else None,
            "emails": sorted({e for g in gs for e in g.emails}),
            "phones": sorted({p for g in gs for p in g.phones}),
            "keys": sorted({g.row_key for g in gs if g.row_key}),
            "contacts": contacts}


def _identity_keys(ident: dict) -> list[str]:
    return ([f"e:{e}" for e in ident["emails"]] + [f"p:{p}" for p in ident["phones"]]
            + [f"n:{k}" for k in ident["keys"]])


def _identity_rows(kind: str, identities: list[list[_Group]], kin: dict[int, int] | None = None
                   ) -> list[tuple[list[str], list[_Group], dict, int]]:
    out = []
    for idx, gs in enumerate(identities):
        ident = _identity_info(gs)
        keys = _identity_keys(ident)
        if (kin or {}).get(idx) is not None:
            ident["kin"] = kin[idx]
        if kind == "candidate":
            out.append((keys, gs, ident, idx))
            continue
        by_conv: dict[str, list[_Group]] = {}
        for g in gs:
            by_conv.setdefault(g.conv, []).append(g)
        if kind == "event":
            for conv, cgs in by_conv.items():
                out.append(([f"{k}|{conv}" for k in keys], cgs, ident, idx))
            continue
        out.extend(_person_event_rows(by_conv, keys, ident, idx))
    return out


def _companies(gs: list[_Group], field: str) -> set[str]:
    return {textutil.loose(x[1]) for g in gs for x in g.fields.get(field, [])} - {""}


def _one_job(a: list[_Group], b: list[_Group]) -> bool:
    """Whether two tellings of an event (same type, same date, two conversations) can be one event: they must not
    name different end clients, nor, when a client is missing on either side, different vendors. Two submissions
    of one consultant on the same day to two clients or vendors are two events."""
    ca, cb = _companies(a, "end_client"), _companies(b, "end_client")
    if ca and cb:
        return _same_client(ca, cb)
    va, vb = _companies(a, "vendor"), _companies(b, "vendor")
    return not (va and vb) or _same_client(va, vb)


def _person_event_rows(by_conv: dict[str, list[_Group]], keys: list[str], ident: dict,
                       idx: int) -> list[tuple[list[str], list[_Group], dict, int]]:
    """One row per event of the person. The same event on the same date told in several conversations (a forward,
    a tracker, a second thread) is one row with all of them as sources, unless they name different clients or
    vendors (_one_job); an offer accepted, "placed" (a PO) and "started" on the same date are one placement; an
    undated event stays per conversation. Groups with no event join every event row of their conversation."""
    plain_of = {conv: [g for g in cgs if not g.event] for conv, cgs in by_conv.items()}
    by_event: dict[str, dict[str, list[_Group]]] = {}
    for conv, cgs in by_conv.items():
        for g in cgs:
            if g.event:
                same = "placement" if g.event in cues.PLACED_EVENTS else g.event
                key = f"{same}|{g.event_date}" if g.event_date else f"{conv}|{g.event}|"
                by_event.setdefault(key, {}).setdefault(conv, []).append(g)
    out = []
    with_event: set[str] = set()
    for key, per_conv in by_event.items():
        clusters: list[list[_Group]] = []
        for conv in sorted(per_conv):
            cgs = per_conv[conv]
            hit = next((cl for cl in clusters if _one_job(cl, cgs)), None)
            if hit is None:
                clusters.append(list(cgs))
            else:
                hit.extend(cgs)
        for egs in clusters:
            convs = sorted({g.conv for g in egs})
            with_event.update(convs)
            # Each row is also keyed by its conversations. When a later wave finds a second event of this type on
            # this date, the shared event|date key is dropped (_assign_rows) and the first row keeps its id.
            own = [""] + [f"|{c}" for c in convs]
            out.append(([f"{k}|{key}{s}" for k in keys for s in own],
                        egs + [p for c in convs for p in plain_of[c]], ident, idx))
    for conv, plain in plain_of.items():
        if conv not in with_event and plain:
            out.append(([f"{k}|{conv}|other|" for k in keys], plain, ident, idx))
    return out


def _attach_code(code: list, identities: list[list[_Group]]) -> dict[int, list]:
    """Code facts (header, resume, subject) join the identity that shares an email or phone, else the one
    identity with the same name that does not conflict. Returns identity index -> facts."""
    if not identities:
        return {}
    info = [_identity_info(gs) for gs in identities]
    at: dict[tuple[str, int], set[int]] = {}
    by_contact: dict[str, set[int]] = {}
    by_name: dict[str, list[int]] = {}
    for i, gs in enumerate(identities):
        for g in gs:
            for item in g.items:
                at.setdefault((g.row_key, item), set()).add(i)
        for e in info[i]["emails"]:
            by_contact.setdefault(f"e:{e}", set()).add(i)
        for ph in info[i]["phones"]:
            by_contact.setdefault(f"p:{ph}", set()).add(i)
        for k in info[i]["keys"]:
            by_name.setdefault(k, []).append(i)
    by_bundle: dict[str, list] = {}
    for f in code:
        bundle = f.grp if f.origin not in ("header", "tracker") else f"{f.grp}|{f.row_key}"
        by_bundle.setdefault(bundle, []).append(f)
    out: dict[int, list] = {}
    # By email (numeric item id), never by the bundle's text ("hdr:10" before "hdr:5"): the order is the same
    # whatever the ids look like.
    for bundle in sorted(by_bundle, key=lambda b: (min(f.item_id if f.item_id is not None else -1
                                                           for f in by_bundle[b]), b)):
        fs = by_bundle[bundle]
        emails = {f.value_norm for f in fs if f.field == "candidate_email"}
        phones = {f.value_norm for f in fs if f.field == "candidate_phone"}
        target = None
        if fs[0].origin in ("header", "tracker"):
            hits = set().union(*(at.get((fs[0].row_key, f.item_id), set()) for f in fs))
            target = next(iter(hits)) if len(hits) == 1 else None
        if target is None:
            hits = set().union(*(by_contact.get(f"e:{e}", set()) for e in emails),
                               *(by_contact.get(f"p:{ph}", set()) for ph in phones))
            hits = {i for i in hits if all(names_fit(k, fs[0].row_key) for k in info[i]["keys"])}
            target = next(iter(hits)) if len(hits) == 1 else None
        if target is None:
            hits = [i for i in by_name.get(fs[0].row_key, [])
                    if _compatible((set(info[i]["emails"]), set(info[i]["phones"])), (emails, phones))]
            target = hits[0] if len(hits) == 1 else None
        if target is not None:
            out.setdefault(target, []).extend(fs)
    return out


def _assign_rows(store, kind: str, row_groups: list[tuple[list[str], list[_Group], dict, int | None]],
                 code_by_identity: dict[int, list]) -> list[Row]:
    # A key shared by two rows of this rebuild (two people with one name) cannot pick a row id; it is dropped.
    counts: Counter = Counter()
    for keys, _, _, _ in row_groups:
        counts.update(set(keys))
    rows: list[Row] = []
    used: set[int] = set()
    for keys, gs, ident, idx in sorted(row_groups, key=lambda r: min(g.first_fact for g in r[1])):
        fallback = f"g:{min(g.grp for g in gs)}"
        own = sorted(k for k in set(keys) if counts[k] == 1) or [fallback]
        row_id = store.row_id_for(own)
        if row_id in used:
            row_id = store.row_id_for([f"{fallback}|{own[0]}"])
        used.add(row_id)
        # A header recruiter is read for one email: it joins only the rows that hold that email (never another
        # event's row of the same person). Each code fact keeps its email's conversation.
        items = {i: g.conv for g in gs for i in g.items}
        code_map: dict[str, list] = {}
        for f in code_by_identity.get(idx, []) if idx is not None else []:
            if f.origin == "header" and f.field not in MULTI_FIELDS and f.item_id not in items:
                continue
            code_map.setdefault(f.field, []).append([f.fact_id, f.value, f.value_norm, f.item_id, f.origin,
                                                     items.get(f.item_id, "")])
        rows.append(Row(row_id=row_id, row_key=own[0], anchored=True,
                        info={"kind": kind, "identity": ident, "who": idx,
                              "groups": [g.as_info() for g in sorted(gs, key=lambda g: g.first_fact)],
                              "code": code_map, "anchor": True}))
    return rows


def _review_key(field: str, value: str, norm: str | None, event: str | None = None):
    if field == "event":
        return norm or textutil.loose(value)
    key = _change_key(field, value, norm or "")
    # A date is the same value only for the same event, as the Date cell shows it: the interview's date never
    # stands for the start's.
    return (event, key) if field == "event_date" else key


def _known_values(rows: list[Row]) -> tuple[dict[int, dict[str, set]], dict[str, str | None]]:
    """Per row: the comparison key of every verified value of each field its cells can show (the AI's verified
    values, and the emails and phones code read, all of which the row shows). A value code read from an email's
    header or subject (the recruiter, the technology) counts only for that same email: it is kept as
    ("item", item_id, key). A resume's skills never count. Also each group's event, because an event date is
    compared only with the dates of the same event."""
    out: dict[int, dict[str, set]] = {}
    events: dict[str, str | None] = {}
    for r in rows:
        known = out.setdefault(r.row_id, {})
        for g in r.info["groups"]:
            events[g["grp"]] = g["event"]
            for field, values in g["fields"].items():
                for x in values:
                    known.setdefault(field, set()).add(_review_key(field, x[1], x[2], g["event"]))
        for field, values in (r.info.get("code") or {}).items():
            for x in values:
                if field in MULTI_FIELDS:
                    known.setdefault(field, set()).add(_review_key(field, x[1], x[2]))
                elif x[4] != "resume":
                    known.setdefault(field, set()).add(("item", x[3], _review_key(field, x[1], x[2])))
    return out, events


def _unverified_entries(unverified: dict[str, list], grp_row: dict[str, int], anchor_field: str,
                        known: dict[int, dict[str, set]] | None = None,
                        events: dict[str, str | None] | None = None) -> list[ReviewEntry]:
    """One entry per value a person should check. Not listed (the facts stay stored): a value the same row
    already shows verified from another block or email (a date: for the same event), or that code read from the
    same email; our own company where the row has the real company; the same value with the same reason again
    (one entry is enough to check it)."""
    known, events = known or {}, events or {}
    out: list[ReviewEntry] = []
    seen: set[tuple] = set()
    for grp in sorted(unverified, key=lambda g: min(f.fact_id for f in unverified[g])):
        fs = sorted(unverified[grp], key=lambda f: f.fact_id)
        row_id = grp_row.get(grp)
        if row_id is None and all(f.verdict == "bad_cite" for f in fs):
            # A row whose name is not where the AI said: one entry for the whole row.
            head = next((f for f in fs if f.field == anchor_field), fs[0])
            extra = len(fs) - 1
            why = verify.reason(head) + (f"; {extra} value{'s' if extra != 1 else ''} not used" if extra > 0 else "")
            out.append(ReviewEntry(row_id=None, about=head.about, field=head.field, value=head.value,
                                   verdict="bad_cite", fact_id=head.fact_id, reason=why))
            continue
        mine = known.get(row_id, {}) if row_id is not None else {}
        for f in fs:
            why = verify.reason(f)
            key = _review_key(f.field, f.value, f.value_norm, events.get(grp))
            if key in mine.get(f.field, ()) or ("item", f.item_id, key) in mine.get(f.field, ()) or (why in (verify._OWN_COMPANY, verify._OWN_PERSON) and
                                                mine.get(f.field)):
                continue
            once = (row_id if row_id is not None else textutil.loose(f.about), f.field, key, why)
            if once in seen:
                continue
            seen.add(once)
            out.append(ReviewEntry(row_id=row_id, about=f.about, field=f.field, value=f.value, verdict=f.verdict,
                                   fact_id=f.fact_id, reason=why))
    return out


def _changed_entries(row: Row) -> list[ReviewEntry]:
    """Values of one event that changed between emails (a start date moved, a rate changed)."""
    out: list[ReviewEntry] = []
    groups = row.info["groups"]
    name = (row.info["identity"]["names"] or [""])[0]
    # The same event type with different dates: in one conversation, or close together across conversations.
    by_event: dict[str, list[tuple]] = {}
    for g in groups:
        if g["event"] and g["event_date"]:
            fid = next((x[0] for x in g["fields"].get("event_date", [])), None)
            val = next((x[1] for x in g["fields"].get("event_date", [])), g["event_date"])
            own = {x[0] for x in g["fields"].get(EVENT_DATE_FIELD.get(g["event"], ""), [])}
            by_event.setdefault(g["event"], []).append((g["email_date"], g["event_date"], val, fid, g["conv"],
                                                        fid in own))
    for ev, items in sorted(by_event.items()):
        items.sort()
        for (d1, e1, v1, _f1, c1, own1), (d2, e2, v2, f2, c2, own2) in zip(items, items[1:], strict=False):
            if e1 == e2 or (c1 == c2 and own1 and own2):
                # (a start's date taken from its start date, in one conversation: "Start date changed" says it)
                continue
            close = abs((date.fromisoformat(e1) - date.fromisoformat(e2)).days) <= SAME_EVENT_DAYS
            if c1 == c2 or close:
                out.append(ReviewEntry(row_id=row.row_id, about=name, field="event_date", value=v2,
                                       verdict="changed", fact_id=f2,
                                       reason=f"{EVENT_LABELS.get(ev, ev)} date changed: {v1} (email of "
                                              f"{_short_date(d1)}) → {v2} (email of {_short_date(d2)})"))
    for field in CHANGE_FIELDS:
        by_conv: dict[str, list[tuple]] = {}
        for g in groups:
            for fid, value, norm, _ in g["fields"].get(field, []):
                by_conv.setdefault(g["conv"], []).append((g["email_date"], fid, value, norm))
        for items in by_conv.values():
            items.sort()
            seen: dict = {}
            for item in items:
                seen.setdefault(_change_key(field, item[2], item[3]), item)
            if len(seen) < 2:
                continue
            first, last = items[0], items[-1]
            if _change_key(field, first[2], first[3]) == _change_key(field, last[2], last[3]):
                vals = list(seen.values())
                first, last = vals[0], vals[-1]
            out.append(ReviewEntry(row_id=row.row_id, about=name, field=field, value=last[2], verdict="changed",
                                   fact_id=last[1],
                                   reason=f"{field_label(field)} changed: {first[2]} (email of "
                                          f"{_short_date(first[0])}) → {last[2]} (email of {_short_date(last[0])})"))
    return out


# ---------------------------------------------------------------------------------------------------------------
# Filters and columns of a version

def _ops_of(store, v: int) -> list[dict]:
    ops: list[dict] = []
    for ver in store.chain(v):
        raw = ver.get("ops") if isinstance(ver, dict) else None
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = []
        ops.extend(o for o in raw or [] if isinstance(o, dict))
    return ops


def _empty_filters() -> Filters:
    return Filters(events=[], event_filter_required=False, skills=[], skill_words=[], skill_meaning="any",
                   date_from=None, date_to=None, date_meaning="event", company=None)


def _apply_set_filters(f: Filters, op: dict) -> None:
    if op.get("events") is not None and op.get("events") != []:
        f.events = [e for e in op["events"] if e in cues.EVENTS]
    if op.get("event_filter_required") is not None:
        f.event_filter_required = bool(op["event_filter_required"])
    if op.get("skills") is not None:
        fams: list[str] = []
        words: list[str] = []
        for term in op["skills"]:
            s = skills.resolve(str(term))
            if s is not None:
                if s.family not in fams:
                    fams.append(s.family)
            elif str(term).strip() and len(words) < 5:
                words.append(str(term).strip()[:40])
        f.skills, f.skill_words = fams, words
    if op.get("skill_meaning") in ("job", "resume", "any"):
        f.skill_meaning = op["skill_meaning"]
    for k in ("date_from", "date_to"):
        if op.get(k) is not None:
            setattr(f, k, _iso(op[k]) if op[k] else None)
    if op.get("date_meaning") in ("event", "email"):
        f.date_meaning = op["date_meaning"]
    if op.get("company") is not None:
        f.company = str(op["company"]).strip()[:60] or None
    if f.date_from and f.date_to and f.date_from > f.date_to:
        f.date_from, f.date_to = f.date_to, f.date_from


def effective_filters(store, v: int) -> Filters:
    """The plan's filters, changed by the set_filters operations of the version's chain."""
    plan = store.plan()
    f = plan.filters() if plan is not None and not _is_directory(store, plan) else _empty_filters()
    f = copy.deepcopy(f)
    for op in _ops_of(store, v):
        if op.get("op") == "set_filters":
            _apply_set_filters(f, op)
    return f


def _base_columns(store, plan: Plan | None) -> list[dict]:
    cols = store.get("columns")
    if not cols and plan is not None:
        cols = list(plan.columns or [])
        try:
            from . import prompts
            std = prompts.STANDARD_FIELDS.get(plan.row_kind or "candidate", ())
        except (ImportError, AttributeError):
            std = ()
        have = {c.get("field") for c in cols if isinstance(c, dict)}
        cols += [{"key": f, "label": field_label(f), "field": f, "hidden": True} for f in std if f not in have]
    out = []
    for c in cols or []:
        if not isinstance(c, dict):
            continue
        fld = c.get("field") or c.get("key")
        if not fld:
            continue
        # a column of the AI's own table keeps its heading as written, a blank one too (never "C2")
        label = str(c.get("label") or "") if c.get("as_written") else c.get("label") or field_label(fld)
        out.append({"key": c.get("key") or fld, "label": label, "field": fld, "hidden": bool(c.get("hidden"))})
        if c.get("kind") in ("date", "number"):
            out[-1]["kind"] = c["kind"]          # a column of the AI's table: its dates or amounts sort as such
    return out


def _columns_after(columns: list[dict], ops: list[dict]) -> list[dict]:
    cols = [dict(c) for c in columns]
    for op in ops:
        name = op.get("op")
        if name not in COLUMN_OPS:
            continue
        if name == "add_column":
            fld = op.get("field")
            hit = next((c for c in cols if c["field"] == fld or c["key"] == fld), None)
            if hit:
                hit["hidden"] = False
                if op.get("label"):
                    hit["label"] = op["label"]
            elif fld:
                cols.append({"key": fld, "label": op.get("label") or field_label(fld), "field": fld,
                             "hidden": False})
            continue
        hit = next((c for c in cols if c["key"] == op.get("column")), None)
        if hit is None:
            continue
        if name == "move_column":
            _move_column(cols, hit, str(op.get("value") or "first"))
            continue
        if name == "hide_column":
            hit["hidden"] = True
        elif name == "show_column":
            hit["hidden"] = False
        elif name == "rename_column" and op.get("label"):
            hit["label"] = str(op["label"])[:60]
    return cols


def _move_column(cols: list[dict], hit: dict, place: str) -> None:
    """Move one column: to the front, to the end, or before or after another column (a missing one: no move)."""
    side, _, other = place.partition(":")
    if side in ("before", "after"):
        if other == hit["key"] or not any(c["key"] == other for c in cols):
            return
        cols.remove(hit)
        at = next(i for i, c in enumerate(cols) if c["key"] == other)
        cols.insert(at + (side == "after"), hit)
        hit["hidden"] = False
        return
    cols.remove(hit)
    if place == "last":
        cols.append(hit)
    else:
        cols.insert(0, hit)
    hit["hidden"] = False


def columns(store, v: int) -> list[dict]:
    """The columns of version v: {key, label, field, hidden}."""
    return _columns_after(_base_columns(store, store.plan()), _ops_of(store, v))


def _pending_fields(store) -> frozenset[str]:
    """Fields an add_field request is still reading (their empty cells show "Reading…"). A column waiting for
    Start (its tasks held) is not read yet either: never "Not stated" before its emails are read (r4-product-3)."""
    return _reading_fields(store)[0]


def _reading_fields(store) -> tuple[frozenset[str], frozenset[str]]:
    """(every field an add_field request has not read yet, the ones of them only waiting for Start): a held
    column's empty cells say "Waiting for Start", never "Reading…" while nothing is read (r5-product-5); once
    its tasks are pending or running, "Reading…"."""
    by_status: dict[str, set[str]] = {}
    try:
        for status in ("pending", "running", "held"):
            out = by_status.setdefault(status, set())
            for t in store.tasks(status=status, kinds=("extract", "ops")):
                payload = t.payload if isinstance(t.payload, dict) else {}
                if t.kind == "extract" and payload.get("add_field"):
                    out.add(str(payload["add_field"]))
                elif t.kind == "ops":
                    for op in payload.get("ops") or []:
                        if isinstance(op, dict) and op.get("op") == "add_field" and op.get("field"):
                            out.add(str(op["field"]))
    except (sqlite3.Error, AttributeError, TypeError):
        return frozenset(), frozenset()
    reading = by_status["pending"] | by_status["running"]
    return frozenset(reading | by_status["held"]), frozenset(by_status["held"] - reading)


# ---------------------------------------------------------------------------------------------------------------
# compose: rows of one version, with its filters

class _Ctx:
    def __init__(self, store, plan: Plan | None, filters: Filters, pending: frozenset[str],
                 rows: list[Row] | None = None, held: frozenset[str] = frozenset()):
        self.plan = plan
        self.kind = plan.row_kind if plan else "candidate"
        self.filters = filters
        self.pending = pending
        self.held = held            # of pending: the fields only waiting for Start ("Waiting for Start")
        # held at the Start card ("held"), or by Stop after Start ("stopped": "Not read yet", until Continue)
        self.held_as = "stopped" if held and store.get("confirmed") else "held"
        events = set(filters.events or [])
        if "placed" in events:
            events |= cues.PLACED_OR_WORKING
        self.events = events
        self.person = _person_of(store, plan)
        # The groups of every identity a row names as its kin (see _identities): only those are kept.
        kin = {(r.info.get("identity") or {}).get("kin") for r in rows or []} - {None}
        self.kin_groups: dict[int, list[dict]] = {}
        for r in rows or []:
            if r.info.get("who") in kin:
                self.kin_groups.setdefault(r.info["who"], []).extend(r.info.get("groups", []))


def _person_of(store, plan: Plan | None) -> dict | None:
    if plan is None or plan.route != "person":
        return None
    who = store.get("person")
    out = {"emails": set(), "keys": set()}
    if isinstance(who, dict):
        if who.get("email"):
            out["emails"].add(str(who["email"]).lower())
        if who.get("name"):
            out["keys"].add(textutil.name_key(str(who["name"])))
    if plan.person:
        if "@" in plan.person:
            out["emails"].update(textutil.emails_in(plan.person))
        else:
            out["keys"].add(textutil.name_key(plan.person))
    out["keys"].discard("")
    # The conversations the pre-index ties to this person by email, phone or resume (not by name alone).
    out["convs"] = {str(c) for c in store.get("person_convs", []) or [] if c}
    # The name is shared when the mailbox holds another person by it (pre-index) or the search found one.
    out["namesakes"] = out["keys"] & (namesakes(store) | {textutil.name_key(str(a.get("name") or ""))
                                                          for a in store.get("also_found", []) or []
                                                          if isinstance(a, dict)})
    return out if out["emails"] or out["keys"] else None


_DATE_FROM = {"from_email": "email", "start_date": "start"}


def _dated(row: Row, g: dict, meaning: str) -> tuple[str | None, str]:
    """(date, where it comes from: "event", "start" or "email") for the date filter: the date the Event date
    cell would show with `g` as the winning event (_value_cell), so a row is never judged by a date it does not
    show. That is the event's stated date (the newest of that event in its conversation); for an offer
    accepted or a PO with none, the job's stated start date; for any other event, its email's sent date."""
    if g.get("event") == "working":
        return None, "email"    # a timesheet's date is not when they were placed: a dated question never takes it
    if meaning == "email":
        return _iso(g["email_date"]), "email"
    cell = _value_cell("event_date", row, g, False)
    d = _iso(str(cell.get("norm") or "")) if cell.get("flag") not in ("missing", "pending") else None
    if d is None:
        return _iso(g["email_date"]), "email"
    return d, _DATE_FROM.get(cell.get("flag"), "event")


def _in_dates(d: str | None, f: Filters) -> bool:
    if not f.date_from and not f.date_to:
        return True
    if not d:
        return False
    return (not f.date_from or d >= f.date_from) and (not f.date_to or d <= f.date_to)


_ByConv = dict[tuple, dict[str, list[str]]]     # (person, conversation) -> company field -> verified values


def _who(row: Row):
    """The person a row is about: rows of one identity (event and person_event rows) share it."""
    who = row.info.get("who")
    return who if who is not None else f"row:{row.row_id}"


def _companies_by_conv(rows: list[Row]) -> _ByConv:
    """(person, conversation) -> company field -> the verified values: a company filter looks only at the row's
    own person, never at another candidate named in the same email."""
    out: _ByConv = {}
    for r in rows:
        who = _who(r)
        for g in r.info.get("groups", []):
            for fld in sorted(verify.COMPANY_FIELDS):
                for _, value, _, _ in g["fields"].get(fld, []):
                    out.setdefault((who, g["conv"]), {}).setdefault(fld, []).append(value)
    return out


def _names(company: str, values) -> bool:
    want = textutil.loose(company)
    return any((have := textutil.loose(v)) and (want in have or have in want) for v in values or [])


def _company_ok(row: Row, conv: str, company: str, by_conv: _ByConv) -> bool:
    """The conversation names the company for this person. The placement email often names only the client;
    the vendor is in the submission of the same job (another conversation about this person with the same end
    client): that counts too, unless this conversation gives that field another value."""
    if not textutil.loose(company):
        return True
    who = _who(row)
    own = by_conv.get((who, conv), {})
    if any(_names(company, values) for values in own.values()):
        return True
    clients = {textutil.loose(v) for v in own.get("end_client", [])} - {""}
    for (w, other), fields in by_conv.items():
        if w != who or other == conv or \
                not _same_client(clients, {textutil.loose(v) for v in fields.get("end_client", [])} - {""}):
            continue
        if any(_names(company, values) and not own.get(fld) for fld, values in fields.items()):
            return True
    return False


def _skill_words_label(f: Filters) -> str:
    labels = [_family_label(x) for x in f.skills] + list(f.skill_words)
    return " or ".join(labels) if labels else "the skill"


def _choose(row: Row, cx: _Ctx, by_conv: _ByConv) -> tuple[dict | None, str | None, dict | None]:
    """(winning group, reason when there is none, the group the reason is about: its event and date are the
    ones the Outside row shows)."""
    groups = row.info.get("groups", [])
    f = cx.filters
    if cx.person is not None:
        ident = row.info.get("identity", {})
        if not set(ident.get("emails", [])) & cx.person["emails"]:
            keys = set(ident.get("keys", []))
            if not keys & cx.person["keys"]:
                return None, "about another person", None
            if cx.person["emails"] and keys & cx.person["namesakes"]:
                # Two people share this name: the person's rows are the ones that give their email (or mentions
                # by name only found in the same conversation, joined to them by _identities), or that come from a
                # conversation the pre-index ties to the person by email, phone or resume.
                if ident.get("emails"):
                    return None, "about another person", None
                if not cx.person["convs"] & {g["conv"] for g in groups}:
                    return None, f"possibly another person named {(ident.get('names') or ['this name'])[0]}", None
    if f.event_filter_required and cx.events:
        passing = [g for g in groups if g["event"] in cx.events]
        if not passing and "start" in cx.events:
            # "who started in 2025": a placement that states its date is a start (a roster lists an Active
            # consultant with a Start Date, and the AI files that row as placed). Its date is the one shown.
            passing = [g for g in groups if g["event"] == "placed" and any(
                _value_cell(fld, row, g, False).get("flag") not in ("missing", "pending", "from_email", None)
                for fld in ("start_date", "event_date"))]
        if not passing:
            if cx.events <= (cues.PLACED_EVENTS | {"placed"}):
                return None, "no placement found", None
            nouns = sorted({EVENT_NOUNS.get(e, e) for e in (f.events or cx.events)})
            return None, f"no {' or '.join(nouns)} found", None
    else:
        passing = list(groups)
    if not passing:
        return None, "nothing found", None
    when = {g["grp"]: _dated(row, g, f.date_meaning) for g in passing}
    dated = [g for g in passing if _in_dates(when[g["grp"]][0], f)]
    if not dated:
        best_any = _best(passing)
        d, how = when[best_any["grp"]]
        note = {"email": ", date taken from the email", "start": ", the start date"}.get(how, "") \
            if f.date_meaning == "event" else ""
        return None, f"outside the dates ({_short_date(d) if d else 'no date'}{note})", best_any
    if f.company:
        ok = [g for g in dated if _company_ok(row, g["conv"], f.company, by_conv)]
        if not ok:
            best = _best(dated)
            return None, _company_reason(f.company, by_conv.get((_who(row), best["conv"]), {})), best
        dated = ok
    win = _best(dated)
    return win, None, win


def _company_reason(company: str, fields: dict[str, list[str]]) -> str:
    """Why a row fails the company filter, naming what its email does say: the filter is any company role
    ("thru Larkspur" is a vendor), so the reason names the client and the vendor it found."""
    seen = [f"{role} {fields[fld][0]}" for fld, role in (("end_client", "client"), ("vendor", "vendor"),
                                                         ("prime_vendor", "prime vendor"),
                                                         ("implementation_partner", "implementation partner"))
            if fields.get(fld)]
    if not seen:
        return f"{company} not named (no client or vendor stated)"
    return f"{company} not named ({', '.join(seen[:2])})"


def _best(groups: list[dict]) -> dict:
    return max(groups, key=lambda g: (g["event_rank"], g["email_date"] or "", g["grp"]))


def _skill_evidence(row: Row, win: dict, cx: _Ctx) -> tuple[list[list], str | None]:
    """(technology evidence that passes, reason the row fails the skill filter or None).
    Evidence items: [fact_id, display label, origin, conv]."""
    f = cx.filters
    groups = row.info.get("groups", [])
    ai = [[fid, _tech_label(value, norm), "ai", g["conv"]]
          for g in groups for fid, value, norm, _ in g["fields"].get("technology", [])]
    ai.sort(key=lambda t: (t[3] != win["conv"],))
    code = [[x[0], _tech_label(x[1], x[2]), x[4], ""] for x in row.info.get("code", {}).get("technology", [])]
    if not f.skills and not f.skill_words:
        return (ai or code), None

    def match(label: str) -> bool:
        return skills.matches(label, list(f.skills), list(f.skill_words))

    if f.skill_meaning in ("resume", "any"):
        good = [t for t in ai + code if match(t[1])]
        return (good, None) if good else ([], f"{_skill_words_label(f)} not found")
    in_conv = [t for t in ai if t[3] == win["conv"]]
    good = [t for t in in_conv if match(t[1])]
    other = [t for t in in_conv if not match(t[1])]
    if good:
        return good + [t for t in ai if t[3] != win["conv"] and match(t[1])], None
    if not other:
        # The placement email often names only the client; the job's skill is in the submission for the same
        # client (another conversation about this candidate). That counts as the job's skill. A mention by name
        # only that a shared name kept apart (_identities) may take it from the one person of that name with
        # contacts in this answer, for the same client; the row still has its "Possibly 2 people" review entry.
        win_clients = _clients(groups, win["conv"])
        linked = [t for t in ai if t[3] != win["conv"] and match(t[1])
                  and _same_client(win_clients, _clients(groups, t[3]))]
        kin = cx.kin_groups.get((row.info.get("identity") or {}).get("kin"), [])
        if not linked and kin:
            linked = [[fid, _tech_label(value, norm), "ai", g["conv"]] for g in kin
                      for fid, value, norm, _ in g["fields"].get("technology", [])
                      if g["conv"] != win["conv"] and match(_tech_label(value, norm))
                      and _same_client(win_clients, _clients(kin, g["conv"]))]
        if linked:
            return linked, None
    subject = [t for t in code if t[2] == "subject" and match(t[1])]
    if subject and not other:
        return subject, None
    if other:
        labels = ", ".join(dict.fromkeys(t[1] for t in other))
        return [], f"different technology ({labels})"
    if any(t[2] == "resume" and match(t[1]) for t in code):
        return [], f"{_skill_words_label(f)} on resume only"
    return [], f"{_skill_words_label(f)} not stated for this job"


def _clients(groups: list[dict], conv: str) -> set[str]:
    """The verified end clients the row's groups in one conversation name (loose form)."""
    return {textutil.loose(x[1]) for g in groups if g["conv"] == conv
            for x in g["fields"].get("end_client", [])} - {""}


def _same_client(a: set[str], b: set[str]) -> bool:
    return any(x in y or y in x for x in a for y in b)


def _tech_label(value: str, norm: str) -> str:
    s = skills.resolve(value or "")
    return s.label if s else (value or norm or "").strip()


def _compose_row(row: Row, cols: list[dict], cx: _Ctx, by_conv: _ByConv) -> dict:
    info = row.info
    win, reason, judged = _choose(row, cx, by_conv)
    # An Outside row shows the event its reason is about (the interview that is outside the dates, not the
    # start that is the person's best event).
    ref = win or judged or (_best(info["groups"]) if info.get("groups") else None)
    evidence: list[list] = []
    if ref is not None:
        evidence, skill_reason = _skill_evidence(row, ref, cx)
        if win is not None and skill_reason:
            reason = skill_reason
    cells = {}
    for c in cols:
        cells[c["key"]] = _field_cell(c["field"], row, ref, evidence, cx)
    tab = "answer" if win is not None and reason is None else "outside"
    return {"id": row.row_id, "cells": cells, "reason": reason if tab == "outside" else None, "tab": tab}


def _field_cell(field: str, row: Row, win: dict | None, evidence: list[list], cx: _Ctx) -> dict:
    info = row.info
    groups = info.get("groups", [])
    pending = cx.held_as if field in cx.held else field in cx.pending
    if win is None:
        return _missing(pending)
    if field == "last_email":
        # The newest email the row was read from (the app's own date, no AI), linked to that email.
        dated = [g for g in groups if _iso(g.get("email_date")) and g.get("item_id") is not None]
        if not dated:
            return _missing(False)
        g = max(dated, key=lambda g: (_iso(g["email_date"]), g["item_id"]))
        d = _iso(g["email_date"])
        return _cell(d, d, [{"item_id": g["item_id"], "email_date": True}], "ok")
    if field in ("candidate_name",) and cx.kind != "requirement":
        names = Counter()
        newest: dict[str, str] = {}
        fids: dict[str, list[int]] = {}
        for g in groups:
            names[g["about"]] += 1
            newest[g["about"]] = max(newest.get(g["about"], ""), g["email_date"] or "")
            for fid, _value, _, _ in g["fields"].get("candidate_name", []):
                fids.setdefault(g["about"], []).append(fid)
        if not names:
            return _missing(pending)
        about = max(names, key=lambda a: (names[a], newest[a]))
        usual = (info.get("identity") or {}).get("name") or {}
        key = textutil.name_key(about)
        if usual.get("v") and usual["v"] != about and usual.get("fids") and key \
                and textutil.name_key(usual["v"]) == key:
            # An event row holds part of the person's emails: the same name written in another order or case
            # ("Varmaan, Nikhil") shows as the person's usual spelling, with that spelling's own sources.
            fids.setdefault(usual["v"], list(usual["fids"]))
            about = usual["v"]
        also = [x for a, ids in fids.items() if a != about for x in ids[:1]]
        return _cell(about, textutil.norm(about), [{"fact_id": x} for x in fids.get(about, [])[:5]], "ok", also)
    if field in MULTI_FIELDS:
        seen: dict[str, tuple] = {}
        backed: Counter = Counter()      # how many sources give each value: the best-backed one shows first

        def take(fid, value, norm) -> None:
            seen.setdefault(norm or value, (value.strip(), fid))
            backed[norm or value] += 1

        for g in sorted(groups, key=lambda g: (g["conv"] != win["conv"], g["email_date"] or "")):
            for fid, value, norm, _ in g["fields"].get(field, []):
                take(fid, value, norm)
        for fid, value, norm, *_ in info.get("code", {}).get(field, []):
            take(fid, value, norm)
        by_conv = info.get("identity", {}).get("contacts", {})
        for conv in sorted({g["conv"] for g in groups}, key=lambda c: (c != win["conv"], c)):
            for fid, value, norm, _ in by_conv.get(conv, {}).get(field, []):
                take(fid, value, norm)
        if not seen:
            # none in this row's own conversations: the person's verified email or phone from their other
            # conversations (a placement read from a tracker, the address from the submission email)
            for conv in sorted(by_conv):
                for fid, value, norm, _ in by_conv[conv].get(field, []):
                    take(fid, value, norm)
        if not seen:
            return _missing(pending)
        order = sorted(seen, key=lambda k: -backed[k])          # stable: ties keep the order found
        seen = {k: seen[k] for k in order}
        values = list(seen.values())
        return _cell("; ".join(v for v, _ in values), "; ".join(seen), [{"fact_id": fid} for _, fid in values], "ok")
    if field == "technology":
        if not evidence:
            return _missing(pending)
        labels: dict[str, int] = {}
        for fid, label, _, _ in evidence:
            labels.setdefault(label, fid)
        return _cell(", ".join(labels), textutil.norm(", ".join(labels)),
                     [{"fact_id": fid} for fid in labels.values()], "ok")
    if field == "event":
        if not win.get("event"):
            return _missing(pending)
        return _cell(EVENT_LABELS.get(win["event"], win["event"]), win["event"],
                     [{"fact_id": win["event_fact"]}] if win.get("event_fact") else [], "ok")
    return _value_cell(field, row, win, pending)


def _display(field: str, value: str, norm: str) -> tuple[str, object]:
    if field in DATE_FIELDS:
        iso = _iso(norm)
        return (iso or value.strip()), (iso or norm)
    if field == "rate":
        amount, _ = verify._money(value)
        return value.strip(), (amount if amount is not None else norm)
    return value.strip(), norm


def _unstated_event_date(win: dict, pending: bool) -> dict:
    """The winning event's emails state no date for it. An offer accepted or a PO ("PO issued ..., effective
    01/06/2025") shows the job's stated start date, marked as the start date. Any other event shows its email's
    sent date, marked as taken from the email: a submission or a requirement is the email itself; for an
    interview or a start ("has joined today") it is the day the email speaks of, or at least the day the
    staff learned of it. Either way it is the date the date filter uses (_dated), never a date the row hides."""
    if win.get("event") in cues.PLACED_EVENTS and win.get("start_date"):
        x = next((x for x in win["fields"].get("start_date", []) if _iso(x[2]) == win["start_date"]), None)
        if x is not None:
            return _cell(win["start_date"], win["start_date"], [{"fact_id": x[0]}], "start_date")
    d = _iso(win.get("email_date"))
    if d and win.get("item_id") is not None and not win.get("date_said"):
        return _cell(d, d, [{"item_id": win["item_id"], "email_date": True}], "from_email")
    return _missing(pending)


def _value_cell(field: str, row: Row, win: dict, pending: bool) -> dict:
    info = row.info
    groups = info.get("groups", [])
    if field == "event_date":
        # The date of the winning event only: never an interview's date shown as the submission's date.
        groups = [g for g in groups if g["event"] == win["event"]]
    same_conv = sorted((g for g in groups if g["conv"] == win["conv"] and g is not win),
                       key=lambda g: g["email_date"] or "", reverse=True)
    others = [] if field == "event_date" else sorted((g for g in groups if g["conv"] != win["conv"]),
                                                     key=lambda g: g["email_date"] or "", reverse=True)
    # A value code read (the recruiter in an email's header) is the row's own only from the winning conversation:
    # the winning email's first, then that conversation's newest email. One from another conversation is marked
    # so, the newest conversation first. Never by the order of item ids as text.
    newest: dict[str, str] = {}
    for g in groups:
        newest[g["conv"]] = max(newest.get(g["conv"], ""), g["email_date"] or "")
    item_date = {g["item_id"]: g["email_date"] or "" for g in groups}
    code = sorted(((x[5] if len(x) > 5 else "", x) for x in info.get("code", {}).get(field, [])),
                  key=lambda t: (t[1][3] == win["item_id"], newest.get(t[0], ""), item_date.get(t[1][3], ""),
                                 t[1][3] if isinstance(t[1][3], int) else -1), reverse=True)
    # The row's own values first (AI, then code), then another conversation's (AI, then code).
    tiers = [([x for g in [win] + same_conv for x in g["fields"].get(field, [])[:1]], "ok"),
             ([x for c, x in code if c == win["conv"]], "ok"),
             ([x for g in others for x in g["fields"].get(field, [])[:1]], "from_other"),
             ([x for c, x in code if c != win["conv"]], "from_other")]
    chosen, flag = next(((vals[0], f) for vals, f in tiers if vals), (None, "ok"))
    if chosen is None:
        if field == "event_date":
            return _unstated_event_date(win, pending)
        return _missing(pending)
    if field in CHANGE_FIELDS or field == "event_date":
        conv_vals = sorted(((g["email_date"] or "", x) for g in [win] + same_conv for x in g["fields"].get(field, [])),
                           key=lambda t: t[0])
        keys = {_change_key(field, x[1], x[2]) for _, x in conv_vals}
        if len(keys) > 1:
            chosen = conv_vals[-1][1]
            flag = "changed"
    fid, value, norm = chosen[:3]
    v, n = _display(field, value, norm)
    mine = _change_key(field, value, norm)
    also: list[int] = []
    seen = {mine}
    # Every other value of the row (an AI's or one code read) shows as also seen.
    for x in [x for g in groups for x in g["fields"].get(field, [])] + [x for _, x in code]:
        k = _change_key(field, x[1], x[2])
        if k not in seen:
            seen.add(k)
            also.append(x[0])
    return _cell(v, n, [{"fact_id": fid}], flag, also)


def _default_sort(rows: list[dict], cx: _Ctx, cols: list[dict]) -> None:
    """Event date, newest first; then the candidate's name (or the job title)."""
    keys = {c["field"]: c["key"] for c in cols}
    date_key = keys.get("event_date")
    name_key = keys.get("job_title" if cx.kind == "requirement" else "candidate_name")
    if name_key:
        rows.sort(key=lambda r: str(r["cells"].get(name_key, {}).get("v") or "").casefold())
    if date_key:
        rows.sort(key=lambda r: _iso(str(r["cells"].get(date_key, {}).get("norm") or "")) or "", reverse=True)


# ---------------------------------------------------------------------------------------------------------------
# Table operations, replayed over composed rows

def _sort_value(field: str, cell: dict):
    norm = cell.get("norm")
    if cell.get("flag") in ("missing", "pending") or (norm is None and not str(cell.get("v") or "").strip()):
        return None             # no value (a cell the AI left blank too): sorted after every value
    if field in DATE_FIELDS:
        return _iso(str(norm or "")) or None
    if isinstance(norm, (int, float)):
        return norm
    if field == "rate":
        amount, _ = verify._money(str(cell.get("v") or ""))
        return amount
    if field == "emails_exchanged":
        m = re.match(r"\d+", str(cell.get("v") or ""))
        return int(m.group(0)) if m else None
    return str(cell.get("v") or "").casefold()


# a column of a table the AI wrote (askjob._agent_table): its cells are text as the emails write them
_AI_FIELD = re.compile(r"c\d{1,3}")
_MONTH_NO = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTH_YEAR = re.compile(r"(?i)(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+((?:19|20)\d{2})")
_WITH_YEAR = re.compile(r"\b(?:19|20)\d{2}\b|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2}\b")
# an amount or a number the cell starts with: "$100/hr C2C", "85", "12 emails", "1,200" (never "Req 4521")
_LEADING_AMOUNT = re.compile(r"\s*(?:US\$|USD\s?|[$₹£€])?\s?\d[\d,]*(?:\.\d+)?(?:\s?[kK])?(?![\d/.-]\d)")


def cell_day(value: str) -> str | None:
    """A cell of the AI's table as a day (ISO), when it is one: "05/06/2024", "May 6, 2024", "2024-05-06",
    "June 2024", "2024". A day written with no year sorts by its month and day."""
    t = " ".join(str(value or "").split())
    if not t or len(t) > 40:
        return None
    m = _MONTH_YEAR.fullmatch(t)
    if m:
        return f"{m.group(2)}-{_MONTH_NO[m.group(1).lower()]:02d}-01"
    iso = _when(t)
    if not iso:
        return None
    return iso if _WITH_YEAR.search(t) else "2000" + iso[4:]


def cell_amount(value: str) -> float | None:
    """A cell of the AI's table as an amount or a number, when it starts with one ("$100/hr C2C", "12 emails")."""
    t = str(value or "")
    if len(t) > 40 or not _LEADING_AMOUNT.match(t):
        return None
    amount, _ = verify._money(t)
    return amount


def column_kind(values: list[str]) -> str | None:
    """"date" when most of a column's cells (two in three) are days, "number" when they are amounts or numbers,
    else None (text): an AI table's sort then goes by date or by amount, never by the letters."""
    present = [v for v in (str(x or "").strip() for x in values) if v and v != NOT_STATED]
    if not present:
        return None
    if 3 * sum(cell_day(v) is not None for v in present) >= 2 * len(present):
        return "date"
    if 3 * sum(cell_amount(v) is not None for v in present) >= 2 * len(present):
        return "number"
    return None


def _typed_values(rows: list[dict], key: str) -> list | None:
    """The sort values of an AI table's column of dates or amounts (None for a cell that is neither: it goes
    last), or None when the column is text."""
    cells = [r["cells"].get(key, {}) for r in rows]
    shown = [str(c.get("v") or "") if c.get("flag") not in ("missing", "pending") else "" for c in cells]
    kind = column_kind(shown)
    if kind is None:
        return None
    read = cell_day if kind == "date" else cell_amount
    return [read(v) if v.strip() else None for v in shown]


def _sort_rows(rows: list[dict], key: str, field: str, desc: bool) -> None:
    """Stable sort by one column; empty cells always go last. A column of the AI's own table sorts by date or by
    amount when its cells are dates or amounts ("05/06/2024", "$100/hr C2C"), never as text."""
    typed = _typed_values(rows, key) if _AI_FIELD.fullmatch(str(field or "")) else None
    keyed = [(typed[n] if typed is not None else _sort_value(field, r["cells"].get(key, {})), r)
             for n, r in enumerate(rows)]
    present = [(v, r) for v, r in keyed if v is not None]
    absent = [r for v, r in keyed if v is None]
    try:
        present.sort(key=lambda t: t[0], reverse=desc)
    except TypeError:
        present.sort(key=lambda t: str(t[0]), reverse=desc)
    rows[:] = [r for _, r in present] + absent


def _number(s) -> float | None:
    amount, _ = verify._money(str(s or ""))
    return amount


def _when(s: str) -> str | None:
    s = (s or "").strip()
    if re.fullmatch(r"\d{4}", s):
        return f"{s}-01-01"
    if re.fullmatch(r"\d{4}-\d{2}", s):
        return f"{s}-01"
    iso = _iso(s)
    if iso:
        return iso
    d = textutil.parse_date(s, date.today())
    return d.isoformat() if d else None


def _contains(text: str, needle: str, needle_loose: str) -> bool:
    if not needle_loose:
        return False
    if needle.casefold() in text.casefold():
        return True
    return needle_loose in textutil.loose(text)


def _word_forms(value: str) -> re.Pattern | None:
    """The word or words as whole words, with or without a plural ending: "ben" is Ben and ben@x, not Bench;
    "submissions" is also "Submission"; "bluepeak" is in rhea@bluepeak.test."""
    words = re.findall(r"[^\W_]+(?:[.@'&-][^\W_]+)*", value or "")
    if not words:
        return None
    parts = []
    for w in words:
        stem = re.escape(w)
        low = w.casefold()
        if len(w) > 3 and low.endswith("ies"):
            stem = re.escape(w[:-3]) + "(?:y|ies)"
        elif len(w) > 3 and low.endswith(("ses", "xes", "ches", "shes")):
            stem = re.escape(w[:-2]) + "(?:es)?"
        elif len(w) > 3 and low.endswith("s") and not low.endswith("ss"):
            stem = re.escape(w[:-1]) + "s?"
        else:
            stem += "(?:e?s)?"
        parts.append(stem)
    return re.compile(r"(?<![^\W_])" + r"[\s,;:/()-]+".join(parts) + r"(?![^\W_])", re.I)


def _row_mentions(row: dict, rx: re.Pattern | None) -> bool:
    if rx is None:
        return False
    for cell in (row.get("cells") or {}).values():
        if not isinstance(cell, dict) or cell.get("flag") in ("missing", "pending"):
            continue
        if rx.search(str(cell.get("v") or "")):
            return True
    return False


def mentions(store, v: int, value: str) -> int:
    """How many rows of version v's answer mention `value` (as whole words) in any cell."""
    rx = _word_forms(value)
    return sum(1 for r in _composed(store, v)["answer"] if _row_mentions(r, rx))


def _row_matches(cell: dict, field: str, match: str, value: str, needle_loose: str = "") -> bool:
    empty = cell.get("flag") in ("missing", "pending") or not str(cell.get("v") or "").strip()
    if match == "empty":
        return empty
    if match == "not_empty":
        return not empty
    text = "" if empty else str(cell.get("v") or "")
    if match == "contains":
        return _contains(text, value, needle_loose)
    if match == "not_contains":
        return not _contains(text, value, needle_loose)
    if match == "equals":
        return textutil.norm(text) == textutil.norm(value)
    if match in ("before", "after"):
        mine = _iso(str(cell.get("norm") or "")) or _when(text)
        other = _when(value)
        if not mine or not other:
            return False
        return mine < other if match == "before" else mine > other
    if match in ("gte", "lte"):
        mine, other = _number(text), _number(value)
        if mine is None or other is None:
            return False
        return mine >= other if match == "gte" else mine <= other
    return True


def _merge_into(target: dict, other: dict, cols: list[dict]) -> None:
    target["cells"] = dict(target["cells"])       # copy on write: composed cells may be shared
    for c in cols:
        key = c["key"]
        a = target["cells"].get(key)
        b = other["cells"].get(key)
        if b is None or b.get("flag") in ("missing", "pending"):
            continue
        if a is None or a.get("flag") in ("missing", "pending"):
            target["cells"][key] = dict(b, src=list(b.get("src", [])), also=list(b.get("also", [])))
            continue
        a = dict(a, src=list(a.get("src", [])), also=list(a.get("also", [])))
        if c["field"] in MULTI_FIELDS or c["field"] == "technology":
            sep = "; " if c["field"] in MULTI_FIELDS else ", "
            parts = [p for p in str(a["v"]).split(sep) if p]
            for p in str(b["v"]).split(sep):
                if p and p not in parts:
                    parts.append(p)
            a["v"] = sep.join(parts)
        elif a.get("v") != b.get("v") and textutil.norm(str(a.get("v"))) != textutil.norm(str(b.get("v"))):
            a["flag"] = "changed"
            a["also"] += [s["fact_id"] for s in b.get("src", []) if isinstance(s, dict) and "fact_id" in s]
        for s in b.get("src", []):
            if s not in a["src"]:
                a["src"].append(s)
        a["also"] += [x for x in b.get("also", []) if x not in a["also"]]
        target["cells"][key] = a
    target.setdefault("merged", []).append(other["id"])


def _dedupe(rows: list[dict], cols: list[dict], column: str | None) -> list[dict]:
    by_field = {c["field"]: c["key"] for c in cols}

    def keys_of(r: dict) -> list[str]:
        if column:
            cell = r["cells"].get(column, {})
            if cell.get("flag") in ("missing", "pending"):
                return []
            return [textutil.norm(str(cell.get("v") or ""))]
        return []

    def run(rows: list[dict], keyfn) -> list[dict]:
        out: list[dict] = []
        first: dict[str, dict] = {}
        for r in rows:
            ks = [k for k in keyfn(r) if k]
            target = next((first[k] for k in ks if k in first), None)
            if target is None:
                out.append(r)
                for k in ks:
                    first[k] = r
            else:
                _merge_into(target, r, cols)
                for k in ks:
                    first.setdefault(k, target)
        return out

    if column:
        return run(rows, keys_of)

    def emails(r: dict) -> list[str]:
        key = by_field.get("candidate_email")
        cell = r["cells"].get(key, {}) if key else {}
        if not key or cell.get("flag") in ("missing", "pending"):
            return []
        return [e.strip().lower() for e in str(cell.get("v") or "").split(";") if e.strip()]

    def names(r: dict) -> list[str]:
        key = by_field.get("candidate_name") or by_field.get("person")
        cell = r["cells"].get(key, {}) if key else {}
        if not key or cell.get("flag") in ("missing", "pending"):
            return []
        return [textutil.name_key(str(cell.get("v") or ""))]

    return run(run(rows, emails), names)


def _replay(state: dict, cols: list[dict], ops: list[dict]) -> int:
    """Apply the row operations in order. Returns how many named rows no longer exist."""
    skipped = 0
    field_of = {c["key"]: c["field"] for c in cols}

    def where(rid):
        for tab in ("answer", "outside", "review_rows"):
            for r in state[tab]:
                if r["id"] == rid:
                    return tab, r
        return None, None

    for op in ops:
        name = op.get("op")
        if name in COLUMN_OPS or name == "set_filters" or name in AI_OPS:
            continue
        if name == "filter_rows":
            key = op.get("column")
            if key not in field_of and key != ANY_COLUMN:
                skipped += 1
                continue
            keep, drop = [], []
            value = str(op.get("value") or "")
            needle = textutil.loose(value)
            rx = _word_forms(value) if key == ANY_COLUMN else None
            for r in state["answer"]:
                if key == ANY_COLUMN:
                    ok = _row_mentions(r, rx) == (op.get("match") != "not_contains")
                else:
                    ok = _row_matches(r["cells"].get(key, {}), field_of[key], op.get("match", "contains"), value,
                                      needle)
                (keep if ok else drop).append(r)
            said = describe([op], cols)
            why = "left out by your change: " + said[:1].lower() + said[1:]
            for r in drop:
                r["reason"] = why
            state["answer"] = keep
            state["outside"] = drop + state["outside"]
        elif name == "sort":
            key = op.get("column")
            if key not in field_of:
                skipped += 1
                continue
            for tab in ("answer", "outside"):
                _sort_rows(state[tab], key, field_of[key], op.get("order") == "desc")
        elif name in ("delete_rows", "include_rows", "exclude_rows"):
            # One pass over the rows per operation (an operation may name 500 rows of 20,000).
            want = list(dict.fromkeys(op.get("rows", [])))
            found = _locate(state, set(want))
            skipped += sum(1 for rid in want if rid not in found)
            stay = "answer" if name == "include_rows" else "outside" if name == "exclude_rows" else None
            moving = [found[rid] for rid in want if rid in found and found[rid][0] != stay]
            gone = {id(r) for _, r in moving}
            for tab in ("answer", "outside", "review_rows"):
                if any(t == tab for t, _ in moving):
                    state[tab] = [r for r in state[tab] if id(r) not in gone]
            if name == "include_rows":
                for _, r in moving:
                    r["reason"] = None
                    r["cells"] = {k: (dict(c, flag="included") if c.get("flag") == "ok" else c)
                                  for k, c in r["cells"].items()}
                    state["answer"].append(r)
            elif name == "exclude_rows":
                for _, r in moving:
                    r["reason"] = "marked not a match by you"
                state["outside"] = [r for _, r in reversed(moving)] + state["outside"]
        elif name == "move_rows":
            # The named rows, in the order named, to the top (or the bottom) of their own tab.
            want = list(dict.fromkeys(op.get("rows", [])))
            found = _locate(state, set(want))
            skipped += sum(1 for rid in want if rid not in found)
            for tab in ("answer", "outside"):
                moving = [found[rid][1] for rid in want if rid in found and found[rid][0] == tab]
                if not moving:
                    continue
                gone = {id(r) for r in moving}
                rest = [r for r in state[tab] if id(r) not in gone]
                state[tab] = rest + moving if op.get("value") == "last" else moving + rest
        elif name == "edit_cell":
            tab, r = where(op.get("row"))
            key = op.get("column")
            if r is None or key not in field_of:
                skipped += 1
                continue
            old = r["cells"].get(key) or _missing(False)
            value = str(op.get("value") or "")
            src = [{"edited": True}] + [s for s in old.get("src", []) if not (isinstance(s, dict) and s.get("edited"))]
            norm = (_iso(value) or _when(value)) if field_of[key] in DATE_FIELDS else textutil.norm(value)
            r["cells"] = dict(r["cells"])
            r["cells"][key] = _cell(value, norm or textutil.norm(value), src, "edited", list(old.get("also", [])))
        elif name == "dedupe":
            col = op.get("column")
            if col is not None and col not in field_of:
                skipped += 1
                continue
            state["answer"] = _dedupe(state["answer"], cols, col)
        elif name == "merge_rows":
            ids = list(op.get("rows", []))
            at = _locate(state, set(ids))
            live = [at[rid] for rid in ids if rid in at]
            skipped += len(ids) - len(live)
            live = list({id(r): (t, r) for t, r in live}.values())
            if len(live) < 2:
                continue
            ttab, target = live[0]
            gone: set[int] = set()
            to_answer = False
            for t, r in live[1:]:
                gone.add(id(r))
                _merge_into(target, r, cols)
                to_answer = to_answer or (t == "answer" and ttab != "answer")
            if to_answer:
                gone.add(id(target))
                target["reason"] = None
            for tab in ("answer", "outside", "review_rows"):
                state[tab] = [r for r in state[tab] if id(r) not in gone]
            if to_answer:
                state["answer"].append(target)
    return skipped


def _locate(state: dict, ids: set) -> dict:
    """Row id -> (tab, row) for the ids asked about, in one pass."""
    out: dict = {}
    if not ids:
        return out
    for tab in ("answer", "outside", "review_rows"):
        for r in state[tab]:
            if r["id"] in ids and r["id"] not in out:
                out[r["id"]] = (tab, r)
    return out


def _copy_cells(cells: dict) -> dict:
    return {k: dict(c, src=list(c.get("src", [])), also=list(c.get("also", []))) for k, c in cells.items()}


# ---------------------------------------------------------------------------------------------------------------
# materialize, counts, undo, apply

_CACHE: OrderedDict = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_SIZE = 8


def _composed(store, v: int) -> dict:
    plan = store.plan()
    rows_rev = int(store.get("rows_rev", 0) or 0)
    pending, held = _reading_fields(store)
    skey = _store_key(store)
    key = (skey, v, rows_rev, pending, held, bool(held) and bool(store.get("confirmed"))) if skey else None
    if key is not None:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit is not None:
                _CACHE.move_to_end(key)
                return hit
    ops = _ops_of(store, v)
    cols = _columns_after(_base_columns(store, plan), ops)
    filters = effective_filters(store, v)
    rows = store.rows()
    state = {"answer": [], "outside": [], "review_rows": []}
    if plan is None or _is_directory(store, plan):
        for r in rows:
            cells = r.info.get("cells", {}) if isinstance(r.info, dict) else {}
            state["answer"].append({"id": r.row_id, "cells": cells, "reason": None})
    else:
        cx = _Ctx(store, plan, filters, pending, rows, held)
        by_conv = _companies_by_conv(rows)
        for r in rows:
            if not r.anchored or not r.info.get("groups"):
                state["review_rows"].append({"id": r.row_id, "cells": {}, "reason": "name not found where cited"})
                continue
            out = _compose_row(r, cols, cx, by_conv)
            state[out.pop("tab")].append(out)
        _default_sort(state["answer"], cx, cols)
        _default_sort(state["outside"], cx, cols)
    skipped = _replay(state, cols, ops)
    result = {"columns": cols, "answer": state["answer"], "outside": state["outside"],
              "review_rows": state["review_rows"], "filters": asdict(filters), "skipped": skipped}
    if key is not None:
        with _CACHE_LOCK:
            _CACHE[key] = result
            _CACHE.move_to_end(key)
            while len(_CACHE) > _CACHE_SIZE:
                _CACHE.popitem(last=False)
    return result


def _review_rows(store, composed: dict) -> list[dict]:
    out = []
    for n, e in enumerate(store.review(), 1):
        out.append({"id": n, "row_id": e.row_id, "about": e.about, "field": e.field, "value": e.value,
                    "why": e.reason, "verdict": e.verdict,
                    "src": [{"fact_id": e.fact_id}] if e.fact_id else []})
    return out


def unread_rows(store) -> list[dict]:
    """Units not read yet (or that could not be read), then conversations not yet turned into units."""
    cap = store.get("cap")
    out: list[dict] = []
    for status, reason in (("unread", "waiting to be read"), ("failed", "could not be read")):
        for u in store.units(status):
            out.append({"id": u.unit_id, "title": u.title, "first_date": u.first_date, "last_date": u.last_date,
                        "item_id": (u.item_ids or [None])[0], "reason": reason})
    for status in ("queued", "over_cap"):
        for r in store.ranked(status):
            reason = ("waiting to be read" if status == "queued"
                      else f"beyond the {cap or 'safety'}-conversation limit (say \"read more\")")
            out.append({"id": r.conv, "title": r.title, "first_date": r.first_date, "last_date": r.last_date,
                        "item_id": (r.item_ids or [None])[0], "reason": reason})
    return out


def materialize(store, v: int, tab: str, *, offset: int = 0, limit: int = 100) -> dict:
    """One page of one tab of version v."""
    if tab not in TABS:
        raise OpError("Unknown tab.")
    composed = _composed(store, v)
    offset = max(0, int(offset or 0))
    limit = max(0, int(limit if limit is not None else 100))
    if tab == "review":
        rows = _review_rows(store, composed)
    elif tab == "unread":
        rows = unread_rows(store)
    else:
        rows = composed[tab]
    page = rows[offset:offset + limit]
    if tab in ("answer", "outside"):
        page = [{"id": r["id"], "cells": _copy_cells(r["cells"]), "reason": r.get("reason")} for r in page]
    else:
        page = copy.deepcopy(page)
    out = {"columns": [dict(c) for c in composed["columns"]], "rows": page, "total": len(rows),
           "filters": dict(composed["filters"]), "skipped": composed["skipped"]}
    if composed["skipped"]:
        n = composed["skipped"]
        out["note"] = f"({n} change{'s' if n != 1 else ''} no longer appl{'y' if n != 1 else 'ies'})"
    return out


def counts(store, v: int) -> dict:
    composed = _composed(store, v)
    return {"answer": len(composed["answer"]), "review": len(store.review()) + len(composed["review_rows"]),
            "outside": len(composed["outside"]), "unread": len(unread_rows(store))}


# words a company's name may end in that do not make it another company ("Northwind Bank" is Northwind)
_COMPANY_TAIL = frozenset("""bank inc inc. llc l.l.c. ltd ltd. limited corp corp. corporation co co. company group
technologies technology tech solutions systems services consulting global usa us financial pvt private""".split())
COUNT_BY_SHOWN = 25          # groups a count by a column names in the chat; the rest are counted as "N more"


def _group_key(value: str) -> str:
    return " ".join(re.sub(r"[^\w@.&' -]+", " ", value.casefold()).replace("&", " and ").split())


def count_by(store, v: int, key: str, *, period: str | None = None) -> tuple[list[tuple[str, int]], int, int]:
    """The rows of version v's answer (what the table shows), counted by one column: ([(value, rows)], rows with no
    value, all rows), most first. Values are grouped as written (case, spacing and punctuation aside); a company
    named with a generic word after it ("Northwind Bank") counts with the same name alone ("Northwind").
    period "month" or "year": a date column counted by its month (YYYY-MM) or year."""
    rows = materialize(store, v, "answer", limit=10 ** 7)["rows"]
    groups: dict[str, Counter] = {}
    blank = 0
    for r in rows:
        cell = (r.get("cells") or {}).get(key) or {}
        value = " ".join(str(cell.get("v") if cell.get("v") is not None else "").split())
        if cell.get("flag") in ("missing", "pending") or not value or value == NOT_STATED:
            blank += 1
            continue
        if period:
            day = _iso(str(cell.get("norm") or "")) or _iso(value)
            if not day:
                blank += 1
                continue
            value = day[:7] if period == "month" else day[:4]
        groups.setdefault(_group_key(value) or value, Counter())[value] += 1
    if not period:
        # "Northwind Bank" with "Northwind": the longer name's extra words are only generic company words. Only when
        # it is the one such longer name: "Apex Systems" and "Apex Technologies" are two companies, and "Apex"
        # alone could be either, so all three stay apart (r3-fixed-b-5)
        base: dict[str, str] = {}
        for k in groups:
            words = k.split()
            for cut in range(len(words) - 1, 0, -1):
                short = " ".join(words[:cut])
                if short in groups and all(w in _COMPANY_TAIL for w in words[cut:]):
                    base[k] = short
                    break
        variants = Counter(base.values())
        for k in sorted(base, key=lambda x: (-len(x.split()), x)):        # the longest first: a chain folds in
            if variants[base[k]] == 1 and k in groups and base[k] in groups:
                groups[base[k]].update(groups.pop(k))
    out = [(c.most_common(1)[0][0], sum(c.values())) for c in groups.values()]
    out.sort(key=(lambda x: x[0]) if period else (lambda x: (-x[1], x[0].casefold())))
    return out, blank, len(rows)


def count_by_text(store, v: int, col: dict, noun: tuple[str, str] | None = None, period: str | None = None) -> str:
    """A count by one column as the chat says it: "12 rows by Client: Northwind Bank 5, Contoso 4, Fabrikam 3.
    1 has no Client." Counted from the rows shown now; rows that need review are not among them, and it says so."""
    one, many = noun or ("row", "rows")
    groups, blank, total = count_by(store, v, col["key"], period=period)
    label = "month" if period == "month" else "year" if period == "year" else str(col.get("label") or col["key"])
    if not total:
        return f"There are no {many} to count by {label}."
    shown = groups[:COUNT_BY_SHOWN]
    parts = [f"{name} {n:,}" for name, n in shown]
    more = len(groups) - len(shown)
    text = f"{total:,} {one if total == 1 else many} by {label}: " + ", ".join(parts)
    if more:
        text += f", and {more:,} more {label}{'' if label.endswith('s') else 's'} with " \
                f"{sum(n for _, n in groups[COUNT_BY_SHOWN:]):,} between them"
    text += "."
    if blank:
        text += f" {blank:,} {'has' if blank == 1 else 'have'} no {label}."
    try:
        review = int(counts(store, v).get("review") or 0)
    except Exception:
        review = 0
    if review:
        text += f" {review:,} more {'needs' if review == 1 else 'need'} review and {'is' if review == 1 else 'are'} " \
                "not counted."
    return text


def sources(store, src: list[dict], *, limit: int | None = 5) -> list[dict]:
    """Display objects for a cell's sources: {fact_id} and {item_id} are resolved through facts, blocks and
    items_meta; {edited} becomes "Edited by you"."""
    wanted = list(src or [])[:limit] if limit is not None else list(src or [])
    fact_ids = [s["fact_id"] for s in wanted if isinstance(s, dict) and isinstance(s.get("fact_id"), int)]
    facts = {f.fact_id: f for f in store.facts(ids=fact_ids)} if fact_ids else {}
    item_ids = {f.item_id for f in facts.values() if f.item_id is not None}
    item_ids |= {s["item_id"] for s in wanted if isinstance(s, dict) and isinstance(s.get("item_id"), int)}
    metas = store.items_meta(sorted(item_ids)) if item_ids else {}
    tz = textutil.tz_minutes(store.get("tz_min"))
    out: list[dict] = []
    for s in wanted:
        if not isinstance(s, dict):
            continue
        if s.get("edited"):
            out.append(_source(None, "", "", CHECK_LABELS["edited"], "edited"))
            continue
        if "fact_id" in s:
            f = facts.get(s["fact_id"])
            if f is None:
                continue
            check = CHECK_LABELS.get(_check_of(f), "")
            d = _source(metas.get(f.item_id), f.block_id or "", f.quote or "", check, f.origin, item_id=f.item_id)
            # An event shows as the Event cell names it ("Started"), also when the email's words re-coded what
            # the model wrote ("other" read as a start, verify); the quote keeps the email's own words.
            value = EVENT_LABELS.get(f.value_norm, f.value) if f.field == "event" else f.value
            d.update({"fact_id": f.fact_id, "value": value, "q_start": f.q_start, "q_end": f.q_end,
                      "attachment": _attachment_name(store, f)})
            out.append(d)
        elif "item_id" in s:
            meta = metas.get(s["item_id"])
            if s.get("email_date"):
                d = _source(meta, "", "", CHECK_LABELS["header"], "header", item_id=s["item_id"])
                d["value"] = textutil.email_day(getattr(meta, "date", ""), tz)
                out.append(d)
            else:
                out.append(_source(meta, "", "", "", "email", item_id=s["item_id"]))
    return out


def _check_of(f) -> str:
    """The CHECK_LABELS key of a fact. A value found away from the block the AI cited, but not in the paragraph
    next to it (a client written once in the subject, a vendor in the email's own text instead of the signature),
    is "Verified (same email)". A date the app read from the email's sentence in place of the sent time the AI
    cited (verify.STATED_DATE) says so, apart from any value the AI cited."""
    if f.origin != "ai":
        return f.origin
    if f.verdict in verify.VERIFIED and getattr(f, "note", "") == verify.STATED_DATE:
        return "ok_read"
    if f.verdict == "ok_near" and f.block_id and f.cite:
        (p1, _, n1), (p2, _, n2) = f.cite.partition(".B"), f.block_id.partition(".B")
        if p1 != p2 or not (n1.isdigit() and n2.isdigit()) or abs(int(n1) - int(n2)) != 1 or n2 == "0":
            return "ok_email"
    return f.verdict


def _source(meta, block: str, quote: str, check: str, origin: str, *, item_id: int | None = None) -> dict:
    return {"item_id": item_id, "block": block, "quote": quote, "check": check,
            "date": getattr(meta, "date", "") or "", "sender": getattr(meta, "sender", "") or "",
            "recipients": getattr(meta, "recipients", "") or "", "subject": getattr(meta, "subject", "") or "",
            "folder": getattr(meta, "folder", "") or "", "attachment": "", "origin": origin,
            "fact_id": None, "value": "", "q_start": 0, "q_end": 0}


_ATT_NAME = re.compile(r"^Attachment:\s*(.*?)\s*\(in E\d+\)")


def _attachment_name(store, f) -> str:
    if f.block_id and f.block_id.startswith("A"):
        head = store.block(f.block_id.split(".", 1)[0] + ".B0")
        if head is not None:
            m = _ATT_NAME.match(head.text or "")
            if m:
                return m.group(1)
    return ""


def company_names(store, limit: int = 500) -> list[str]:
    """Client and vendor names verified in this answer (end client, vendor, prime vendor, implementation
    partner), so "only Northwind" can be told from "only C2C"."""
    seen: dict[str, str] = {}
    for f in store.facts(verdicts=verify.VERIFIED):
        if f.field in verify.COMPANY_FIELDS and f.value:
            seen.setdefault(textutil.loose(f.value), f.value)
            if len(seen) >= limit:
                break
    return list(seen.values())


def undo(store) -> int:
    v = store.current_v()
    ver = store.version(v)
    parent = ver.get("parent") if ver else None
    if not parent:
        return v
    store.set_current(parent)
    return parent


def apply_local(store, base_v: int, ops: list[dict], label: str | None = None, origin: str = "user", *,
                expect_current: bool = False) -> int:
    """Record the local operations as a new version on top of base_v; returns the new version. With
    expect_current, base_v must still be the current version when the version is written (askstore raises
    VersionConflict otherwise)."""
    cols = columns(store, base_v)
    local, _ = split_ops(validate_ops(ops, cols))
    if not local:
        return base_v
    chain = store.chain(base_v)
    if len(chain) >= MAX_VERSIONS or len(_ops_of(store, base_v)) + len(local) > MAX_CHAIN_OPS:
        raise ChainFull(TOO_MANY_CHANGES)
    return store.add_version(base_v, (label or describe(local, cols))[:200], local, origin,
                             expect_current=base_v if expect_current else None)


# ---------------------------------------------------------------------------------------------------------------
# Validation and descriptions

def _int_list(v, name: str) -> list[int]:
    if not isinstance(v, list) or not v or len(v) > 500:
        raise OpError(f"Say which rows to {name}.")
    out = []
    for x in v:
        if isinstance(x, bool) or not isinstance(x, int):
            raise OpError("Row numbers must be whole numbers.")
        out.append(x)
    return out


def _text(v, limit: int, what: str) -> str:
    if not isinstance(v, str) or not v.strip():
        raise OpError(f"{what} is missing.")
    return v.strip()[:limit]


def validate_ops(ops: list[dict], columns: list[dict]) -> list[dict]:
    """Clean and check operations against the columns; raises OpError with a plain message."""
    if not isinstance(ops, list):
        raise OpError("The changes could not be read.")
    if len(ops) > MAX_OPS:
        raise OpError(f"At most {MAX_OPS} changes at a time.")
    keys = {c["key"] for c in columns}
    fields = set(_fields_known())
    out: list[dict] = []
    for op in ops:
        if not isinstance(op, dict) or op.get("op") not in LOCAL_OPS + AI_OPS:
            raise OpError("One of the changes is not something the table can do.")
        name = op["op"]
        clean: dict = {"op": name}
        if any(op.get(k) is not None and not isinstance(op.get(k), str) for k in ("column", "field")):
            raise OpError("That column is not in this table.")      # a list or object is no column name
        anywhere = name == "filter_rows" and op.get("column") == ANY_COLUMN
        if name in ("filter_rows", "sort", "hide_column", "show_column", "rename_column", "edit_cell", "move_column"):
            if op.get("column") not in keys and not anywhere:
                raise OpError("That column is not in this table.")
            clean["column"] = op["column"]
        if name == "filter_rows":
            match = op.get("match") or "contains"
            if match not in MATCHES or (anywhere and match not in ("contains", "not_contains")):
                raise OpError("That filter is not one the table knows.")
            clean["match"] = match
            if match not in ("empty", "not_empty"):
                clean["value"] = _text(op.get("value"), 200, "The value to filter by")
        elif name == "sort":
            clean["order"] = "desc" if op.get("order") == "desc" else "asc"
        elif name == "rename_column":
            clean["label"] = _text(op.get("label"), 60, "The new column name")
        elif name == "move_column":
            place = str(op.get("value") or "first").strip().lower()
            side, _, other = place.partition(":")
            if place not in _PLACES and not (side in ("before", "after") and other in keys):
                raise OpError("Say where the column goes: first, last, or next to another column.")
            clean["value"] = place
        elif name == "move_rows":
            clean["rows"] = _int_list(op.get("rows"), "move")
            clean["value"] = "last" if str(op.get("value") or "").strip().lower() == "last" else "first"
        elif name in ("delete_rows", "include_rows", "exclude_rows", "merge_rows"):
            clean["rows"] = _int_list(op.get("rows"), {"delete_rows": "delete", "include_rows": "include",
                                                       "exclude_rows": "mark", "merge_rows": "merge"}[name])
            if name == "merge_rows" and len(set(clean["rows"])) < 2:
                raise OpError("Pick at least two rows to merge.")
        elif name == "edit_cell":
            row = op.get("row")
            if isinstance(row, bool) or not isinstance(row, int):
                raise OpError("Say which row to edit.")
            clean["row"] = row
            value = op.get("value")
            if not isinstance(value, str) or len(value) > 500:
                raise OpError("The new value is too long.")
            clean["value"] = value.strip()
        elif name == "dedupe":
            col = op.get("column")
            if col is not None and col not in keys:
                raise OpError("That column is not in this table.")
            clean["column"] = col
        elif name in ("add_column", "add_field"):
            fld = op.get("field")
            if fld not in fields and fld not in keys:
                raise OpError("The table cannot add that column.")
            if name == "add_field" and fld not in fields:
                raise OpError("The table cannot add that column.")
            clean["field"] = fld
            label = op.get("label")
            clean["label"] = (label.strip()[:60] if isinstance(label, str) and label.strip() else field_label(fld))
        elif name == "set_filters":
            clean.update(_clean_filters(op))
        elif name == "read_more":
            n = op.get("n")
            if n is None:
                n = 50
            if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 400:
                raise OpError("Say how many more conversations to read (1 to 400).")
            clean["n"] = n
        out.append(clean)
    return out


def _clean_filters(op: dict) -> dict:
    out: dict = {}
    events = op.get("events")
    if events is not None:
        if not isinstance(events, list) or any(e not in cues.EVENTS for e in events):
            raise OpError("That is not an event the table knows.")
        out["events"] = list(dict.fromkeys(events))
    else:
        out["events"] = None
    req = op.get("event_filter_required")
    out["event_filter_required"] = bool(req) if req is not None else None
    sk = op.get("skills")
    if sk is not None:
        if not isinstance(sk, list) or len(sk) > 10 or any(not isinstance(s, str) or len(s) > 40 for s in sk):
            raise OpError("Name at most 10 skills.")
        out["skills"] = [s.strip() for s in sk if s.strip()]
    else:
        out["skills"] = None
    for k, allowed in (("skill_meaning", ("job", "resume", "any")), ("date_meaning", ("event", "email"))):
        v = op.get(k)
        if v is not None and v not in allowed:
            raise OpError("That filter setting is not one the table knows.")
        out[k] = v
    for k in ("date_from", "date_to"):
        v = op.get(k)
        if v is None or v == "":
            out[k] = v
        elif not isinstance(v, str) or not _iso(v):
            raise OpError("Dates must look like 2025-01-31.")
        else:
            out[k] = _iso(v)
    company = op.get("company")
    if company is not None and not isinstance(company, str):
        raise OpError("The client name could not be read.")
    out["company"] = company.strip()[:60] if isinstance(company, str) else None
    return out


def split_ops(ops: list[dict]) -> tuple[list[dict], list[dict]]:
    """(local, ai). An add_field is also recorded locally as add_column, so Undo removes the column."""
    local: list[dict] = []
    ai: list[dict] = []
    added = {o.get("field") for o in ops if o.get("op") == "add_column"}
    for op in ops:
        name = op.get("op")
        if name in AI_OPS:
            ai.append(op)
            if name == "add_field" and op.get("field") not in added:
                local.append({"op": "add_column", "field": op.get("field"), "label": op.get("label")})
                added.add(op.get("field"))
        elif name in LOCAL_OPS:
            local.append(op)
    return local, ai


_MATCH_WORDS = {"contains": "contains", "equals": "is", "not_contains": "does not contain", "empty": "is empty",
                "not_empty": "is not empty", "before": "is before", "after": "is after", "gte": "is at least",
                "lte": "is at most"}


def _describe_filters(op: dict) -> str:
    parts = []
    if op.get("events"):
        evs = set(op["events"])
        if evs <= (cues.PLACED_EVENTS | {"placed"}) and len(evs) >= 2:
            parts.append("placements")
        else:
            parts.append(" or ".join(EVENT_LABELS.get(e, e).lower() for e in op["events"]))
    if op.get("skills") is not None:
        parts.append("skills: " + (", ".join(op["skills"]) or "any"))
    if op.get("skill_meaning"):
        parts.append({"job": "skill must be the job's", "resume": "skill on the resume counts",
                      "any": "skill anywhere"}[op["skill_meaning"]])
    df, dt = op.get("date_from"), op.get("date_to")
    if df == "" and dt == "":
        parts.append("any dates")
    elif df or dt:
        parts.append(f"dates {df or '…'} to {dt or '…'}")
    if op.get("date_meaning"):
        parts.append("dates mean " + ("email dates" if op["date_meaning"] == "email" else "event dates"))
    if op.get("company") == "":
        parts.append("any client")
    elif op.get("company"):
        parts.append(f"client {op['company']}")
    return "changed what counts: " + ("; ".join(parts) if parts else "no change")


def describe(ops: list[dict], columns: list[dict]) -> str:
    """A plain label for a list of operations, such as "Hid Rate; sorted by Start date"."""
    label = {c["key"]: c["label"] for c in columns}
    label.update({c["field"]: label.get(c["key"], c["label"]) for c in columns})
    date_cols = {c["key"] for c in columns if c["field"] in DATE_FIELDS or c.get("kind") == "date"}
    number_cols = {c["key"] for c in columns if c.get("kind") == "number"}

    def col(k) -> str:
        return label.get(k) or field_label(str(k or ""))

    def rows(n: int) -> str:
        return f"{n} row{'s' if n != 1 else ''}"

    parts: list[str] = []
    for op in ops:
        name = op.get("op")
        if name == "filter_rows" and op.get("column") == ANY_COLUMN:
            no = " do not" if op.get("match") == "not_contains" else ""
            parts.append(f"only rows that{no} mention {op.get('value')}")
        elif name == "filter_rows":
            value = f" {op.get('value')}" if op.get("match") not in ("empty", "not_empty") else ""
            parts.append(f"only rows where {col(op.get('column'))} {_MATCH_WORDS.get(op.get('match'), 'contains')}"
                         f"{value}")
        elif name == "sort":
            desc = op.get("order") == "desc"
            way = ("newest first" if desc else "oldest first") if op.get("column") in date_cols else \
                  ("highest first" if desc else "lowest first") if op.get("column") in number_cols else \
                  ("Z to A" if desc else "A to Z")
            parts.append(f"sorted by {col(op.get('column'))}, {way}")
        elif name == "hide_column":
            parts.append(f"hid {col(op.get('column'))}")
        elif name == "show_column":
            parts.append(f"showed {col(op.get('column'))}")
        elif name == "rename_column":
            parts.append(f"renamed {col(op.get('column'))} to {op.get('label')}")
        elif name == "move_column":
            side, _, other = str(op.get("value") or "first").partition(":")
            parts.append(f"moved {col(op.get('column'))} " + (f"{side} {col(other)}" if other else
                                                                 "to the end" if side == "last" else "to the front"))
        elif name == "move_rows":
            parts.append(f"moved {rows(len(op.get('rows', [])))} to the "
                         + ("bottom" if op.get("value") == "last" else "top"))
        elif name == "delete_rows":
            parts.append(f"deleted {rows(len(op.get('rows', [])))}")
        elif name == "include_rows":
            parts.append(f"included {rows(len(op.get('rows', [])))}")
        elif name == "exclude_rows":
            parts.append(f"marked {rows(len(op.get('rows', [])))} not a match")
        elif name == "edit_cell":
            parts.append(f"edited {col(op.get('column'))}")
        elif name == "dedupe":
            parts.append("removed duplicates" + (f" by {col(op.get('column'))}" if op.get("column") else ""))
        elif name == "merge_rows":
            parts.append(f"merged {rows(len(op.get('rows', [])))}")
        elif name == "add_column":
            parts.append(f"added {op.get('label') or field_label(op.get('field') or '')} column")
        elif name == "add_field":
            parts.append(f"reading emails again for {op.get('label') or field_label(op.get('field') or '')}")
        elif name == "read_more":
            parts.append(f"reading {op.get('n', 50)} more conversations")
        elif name == "set_filters":
            parts.append(_describe_filters(op))
    text = "; ".join(p for p in parts if p)
    return (text[:1].upper() + text[1:]) if text else "No change"
