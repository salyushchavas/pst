"""Emails written as a form of the very fields a list asks for (no AI, no money).

Offices confirm things to each other in one shape: an email with a line for each fact ("Name: …", "Vendor: …",
"Rate: …", "Start date: …"). A list read from spreadsheets alone misses what is only written there. find() picks
these emails out with the search index and the lines themselves, so collect can read just them: a few emails, not the
mailbox. What such an email says is still judged and copied by the AI and checked word for word like any other.

Nothing here knows a business: a line serves a field when its label is the field's own words, or its kind (an email,
a phone, a date, a sum of money, a person's name)."""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from . import contacts, tablecheck, textutil

MIN_FIELDS = 4                    # a form serves four of the list's fields at least (fewer: a signature does too)
MOST = 0.7                        # ... and most of them
MAX_LOOKED = 30_000               # emails whose lines are looked at (newest first)
GAP = 2                           # lines between two label lines that still belong to one form
_LINE = re.compile(r"^[ \t>*\u2022\-]*([A-Za-z][^:\n]{1,58}?)[ \t]*:[ \t]*(\S[^\n]{0,160})$", re.M)
_HEADERS = frozenset("from sent to cc bcc subject date importance attachments when where reply-to".split())
_DATE_FIELD = re.compile(r"(?i)\b(?:date|day)\b")
_SMALL = frozenset("the a an our their its his her of in on for per to by".split())


@dataclass(frozen=True)
class Form:
    item: int
    date: str
    values: dict[str, str]
    chars: int


def _words(s: str) -> list[str]:
    return [w for w in contacts._fold(s).split() if w not in _SMALL]


def _same(a: str, b: str) -> bool:
    s, l = sorted((a, b), key=len)
    return a == b or (len(s) >= 4 and l.startswith(s) and len(l) - len(s) <= 3)


def _holds(label: Sequence[str], words: Sequence[str]) -> bool:
    return bool(words) and all(any(_same(w, x) for x in label) for w in words)


def serves(label: str, value: str, fields: Sequence[str], roles: Mapping[str, str],
           said: Mapping[str, Sequence[str]] | None = None) -> str:
    """The field a "label: value" line gives a value for, or ""."""
    label = re.sub(r"\([^)]*\)", " ", label)
    ws = _words(label)
    if not ws or len(ws) > 6 or contacts._fold(label) in _HEADERS:
        return ""
    kind = {f: role for role, f in roles.items()}
    for f in fields:                               # the field's own words first ("Vendor name" is the vendor, not a name)
        if kind.get(f) != "name" and (_holds(ws, _words(f)) or _holds(ws, tuple((said or {}).get(f) or ()))):
            if (not _DATE_FIELD.search(f) and not tablecheck.money_head(f)) or re.search(r"\d", value):
                return f
    for f in fields:
        role = kind.get(f)
        if role == "email" and {"email", "mail", "emails"} & set(ws) and textutil.EMAIL_RE.search(value):
            return f
        if role == "phone" and contacts.contact_column(label) == "phone" and re.search(r"\d{3}", value):
            return f
        if role == "name" and ws[-1] == "name" and len(ws) <= 3 and contacts._looks_like_name(value):
            return f
        if not role and tablecheck.money_head(f) and tablecheck.money_head(label) and re.search(r"\d", value):
            return f
        if not role and _DATE_FIELD.search(f) and "date" in ws and re.search(r"\d", value):
            return f
    return ""


def form_in(text: str, fields: Sequence[str], roles: Mapping[str, str],
            said: Mapping[str, Sequence[str]] | None = None) -> dict[str, str]:
    """The fullest form of a text: {field: value}, the first value of each field in one run of label lines."""
    best: dict[str, str] = {}
    run: dict[str, str] = {}
    end = None
    for m in _LINE.finditer(text):
        between = text[end: m.start()] if end is not None else ""
        header = contacts._fold(m.group(1)) in _HEADERS
        if header or (between and sum(1 for x in between.splitlines() if x.strip()) > GAP):
            best, run = (run if len(run) > len(best) else best), {}
        end = m.end()
        if header:
            continue
        f = serves(m.group(1), m.group(2), fields, roles, said)
        if f and f not in run:
            run[f] = m.group(2).strip()
    return run if len(run) > len(best) else best


def needed(n_fields: int) -> int:
    """How many of a list's fields an email must give to be a form of it (0: this list is not looked for in forms)."""
    return max(MIN_FIELDS, math.ceil(MOST * n_fields)) if n_fields >= MIN_FIELDS else 0


def _groups(fields: Sequence[str], roles: Mapping[str, str], said: Mapping[str, Sequence[str]]) -> dict[str, str]:
    """field -> the search expression an email that serves it must match."""
    kind = {f: role for role, f in roles.items()}
    out = {}
    for f in fields:
        role = kind.get(f)
        ws = ["name"] if role == "name" else ["email", "mail", "emails"] if role == "email" else \
            ["phone", "mobile", "cell", "contact", "tel"] if role == "phone" else \
            sorted(tablecheck._MONEY_HEAD) if tablecheck.money_head(f) else ["date"] if _DATE_FIELD.search(f) else []
        said_f = [w for w in said.get(f) or () if w.isalnum()]
        own = [w for w in _words(f) if w.isalnum()] if not ws else []
        parts = [f'"{w}"' for w in ws] + ([" AND ".join(f'"{w}"*' for w in own)] if own else []) + \
            (["(" + " AND ".join(f'"{w}"*' for w in said_f) + ")"] if said_f else [])
        out[f] = " OR ".join(parts)
    return out


def find(conn: sqlite3.Connection, fields: Sequence[str], key: str, roles: Mapping[str, str],
         said: Mapping[str, Sequence[str]] | None = None, eligible: str = "1",
         stop: Callable[[], None] = lambda: None) -> tuple[list[Form], bool]:
    """The emails written as a form of these fields, each different form once (the first email that has it), newest
    first; and whether some emails were left unlooked at (more than MAX_LOOKED). key: the field that says who or what
    a record is; a form without it is no record."""
    need = needed(len(fields))
    if not need or key not in fields:
        return [], False
    hits: dict[int, int] = {}
    keyed: set[int] = set()
    for f, expr in _groups(fields, roles, said or {}).items():
        try:
            ids = [int(r[0]) for r in conn.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (expr,))]
        except sqlite3.Error:
            return [], False
        for i in ids:
            hits[i] = hits.get(i, 0) + 1
        if f == key:
            keyed = set(ids)
    ids = sorted((i for i, n in hits.items() if n >= need and i in keyed), reverse=True)
    dated: list[tuple[str, int]] = []
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        dated += [(str(d or ""), int(i)) for i, d in conn.execute(
            f"SELECT i.id, i.date FROM items i WHERE {eligible} AND i.id IN ({','.join('?' * len(part))})", part)]
    dated.sort(reverse=True)
    more = len(dated) > MAX_LOOKED
    first: dict[tuple, Form] = {}
    for k, (day, item) in enumerate(reversed(dated[:MAX_LOOKED])):          # oldest first: a reply quotes the form again
        if k % 200 == 0:
            stop()
        text = contacts.email_text(conn, item)
        got = form_in(text.replace("\r\n", "\n").replace("\r", "\n"), fields, roles, said)
        if len(got) >= need and key in got:
            first.setdefault(tuple(contacts._fold(re.sub(r"<[^>]*>", "", got.get(f, ""))) for f in fields),
                             Form(item, day, got, len(text)))
    return sorted(first.values(), key=lambda x: (x.date, x.item), reverse=True), more
