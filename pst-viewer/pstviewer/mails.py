"""Lists of emails, counted and listed straight from the mailbox with no AI: "how many emails did we send to
rhea@bluepeak.com, list them", "emails from Bob about the invoice in March".

"We" is the mailbox's owner: an email counts as sent by us when the owner sent it (items.direction) or when it
sits in a Sent folder (an owner known only by an Exchange address has no sender_email)."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date, timedelta

from . import funnel, indexdb, people, skills
from .askstore import ItemMeta, Plan, Row
from .search import _fts_term
from .textutil import email_day, loose

log = logging.getLogger("pstviewer.ask")

MAX_MAILS = 20_000            # rows kept (newest first); the count is still the whole count
SENT_FOLDER_NAMES = ("sent items", "sent mail", "sent", "sent messages", "gesendete elemente", "éléments envoyés",
                     "elementos enviados", "posta inviata", "verzonden items")
_BASE = ("i.parent_item_id IS NULL AND i.dup_of IS NULL "
         "AND i.item_type IN ('mail', 'post', 'meeting', 'report')")
_CHUNK = 500

MAIL_COLUMNS = (
    ("date", "Date", "email_date", False),
    ("direction", "Sent or received", "direction", False),
    ("from", "From", "from", False),
    ("to", "To", "to", False),
    ("subject", "Subject", "subject", False),
    ("attachments", "Attachments", "attachments", False),
    ("cc", "Cc", "cc", True),
    ("folder", "Folder", "folder", True),
)


def mail_columns() -> list[dict]:
    return [{"key": k, "label": label, "field": field, "hidden": hidden} for k, label, field, hidden in MAIL_COLUMNS]


def mailbox_dates(conn) -> dict:
    """The mailbox's first and last day, which is all rule_dates needs to read "in March" as this mailbox's."""
    r = conn.execute(f"SELECT MIN(substr(i.date, 1, 10)), MAX(substr(i.date, 1, 10)) FROM items i "
                     f"WHERE {_BASE} AND i.date <> ''").fetchone()
    return {"date_from": r[0], "date_to": r[1]} if r and r[0] else {}


def plan_for(request: str, conn, today: date) -> Plan | None:
    """The mail-list plan of a question (None when it is not one), its dates read against this mailbox."""
    from . import askplan
    found = askplan.mails_request(request)
    if found is None:
        return None
    return askplan.mails_plan_for(request, found, today=today, stats=mailbox_dates(conn))


def _sent_sql(conn) -> str:
    ids = [r[0] for r in conn.execute(
        f"SELECT id FROM folders WHERE lower(name) IN ({','.join('?' * len(SENT_FOLDER_NAMES))})", SENT_FOLDER_NAMES)]
    folders = f" OR i.folder_id IN ({','.join(str(int(i)) for i in ids)})" if ids else ""
    return f"(i.direction = 'sent'{folders})"


def _who(conn, person: str) -> tuple[dict | None, list[int], list[dict]]:
    """(the person or company, their person ids, others with the same name) for a name or an address. A name
    shown with its address ("Rhea Castellan <rhea@x.com>", as a list keeps its person) is that address."""
    shown = re.search(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", person or "")
    if shown:
        person = shown.group(0)
    matches = funnel.resolve_person(conn, person)
    if matches:
        who = matches[0]
        return who, people._person_ids(conn, who)[0], matches[1:6]
    # Not a person: a company, by the first part of its domain ("northwind" -> northwindbank.com)
    key = loose(person)
    if len(key) >= 4 and "@" not in person:
        own = indexdb.owner(conn).get("domain") or ""
        rows = conn.execute("SELECT pid, domain FROM ix.people WHERE kind IN ('internal', 'external') AND domain <> ? "
                            "AND replace(replace(lower(domain), '-', ''), '.', '') LIKE ?", (own, key + "%")).fetchall()
        domains = sorted({r[1] for r in rows})
        if rows and len(domains) <= 3:
            return {"name": person, "email": "", "domain": ", ".join(domains)}, [r[0] for r in rows], []
    return None, [], []


def is_known(conn, name: str) -> bool:
    """Is `name` someone in this mailbox (a person, an address, or a company by its domain)?"""
    try:
        return _who(conn, name)[0] is not None
    except sqlite3.Error:
        return True                     # cannot tell: read as a name, as before


def _terms(words: list[str]) -> str | None:
    """An FTS expression: every word must appear (subject, body, people, attachment names)."""
    out = []
    for w in words:
        t = _fts_term(w, phrase=skills.prefix_clash(w) or " " in w.strip())
        if t:
            out.append(t)
    return " AND ".join(out) or None


def mail_rows(conn, plan: Plan, *, tz_min: int = 0) -> dict:
    """The emails a mail-list plan asks for, newest first. Returns {"rows": [Row], "metas": [ItemMeta],
    "count", "who", "also_found", "not_found", "cut", "owner"}; row ids are set by the caller."""
    sent = _sent_sql(conn)
    where, args = [_BASE], []
    who, pids, also, not_found = None, [], [], None
    if plan.person:
        who, pids, also = _who(conn, plan.person)
        if not pids:
            not_found = plan.person
    if not_found is None:
        if pids:
            marks = ",".join("?" * len(pids))
            role = {"sent": " AND role IN ('to', 'cc', 'bcc')", "received": " AND role = 'from'"}.get(plan.direction, "")
            where.append(f"i.id IN (SELECT item_id FROM ix.person_items WHERE pid IN ({marks}){role})")
            args += pids
        if plan.direction == "sent":
            where.append(sent)
        elif plan.direction == "received":
            where.append(f"NOT {sent}")
        # Days are the user's: a day wider on each side in UTC, then each email's own day is checked below.
        if plan.date_from:
            where.append("i.date >= ?")
            args.append((date.fromisoformat(plan.date_from) - timedelta(days=1)).isoformat())
        if plan.date_to:
            where.append("i.date < ?")
            args.append((date.fromisoformat(plan.date_to) + timedelta(days=2)).isoformat())
        expr = _terms(plan.extra_terms or [])
        if expr:
            where.append("i.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
            args.append(expr)
    found: list[sqlite3.Row] = []
    if not_found is None:
        try:
            found = _select(conn, where, args, sent)
        except sqlite3.OperationalError as e:        # a search expression FTS cannot read
            log.info("mail list search failed: %s", type(e).__name__)
            found = []
    lo, hi = plan.date_from or "", plan.date_to or ""
    picked = []
    for r in found:
        day = email_day(r["date"], tz_min)
        if (lo and (not day or day < lo)) or (hi and (not day or day > hi)):
            continue
        picked.append((r, day))
    count = len(picked)
    picked = picked[:MAX_MAILS]
    rows, metas = _rows(conn, picked)
    owner = indexdb.owner(conn).get("email") or ""
    return {"rows": rows, "metas": metas, "count": count, "who": who, "also_found": also, "not_found": not_found,
            "cut": count > len(picked), "owner": owner}


def _select(conn, where: list[str], args: list, sent: str) -> list[sqlite3.Row]:
    return conn.execute(
        f"""SELECT i.id, i.date, i.sender_name, i.sender_email, i.to_text, i.cc_text, i.subject,
                   fo.path AS folder, CASE WHEN {sent} THEN 1 ELSE 0 END AS mine
            FROM items i LEFT JOIN folders fo ON fo.id = i.folder_id
            WHERE {' AND '.join(where)} ORDER BY i.date DESC, i.id DESC""", args).fetchall()


def rows_for_items(conn, item_ids: list[int], *, tz_min: int = 0) -> tuple[list[Row], list[ItemMeta]]:
    """Mail-list rows for these emails (the ones a written answer quotes), newest first."""
    ids = sorted({int(i) for i in item_ids if i is not None})[:MAX_MAILS]
    if not ids:
        return [], []
    found = _select(conn, ["i.id IN (SELECT value FROM json_each(?))"], [json.dumps(ids)], _sent_sql(conn))
    return _rows(conn, [(r, email_day(r["date"], tz_min)) for r in found])


def _rows(conn, picked: list[tuple[sqlite3.Row, str]]) -> tuple[list[Row], list[ItemMeta]]:
    atts = _attachments(conn, [r["id"] for r, _ in picked])
    rows: list[Row] = []
    for r, day in picked:
        src = [{"item_id": r["id"]}]
        names = atts.get(r["id"], [])
        cells = {
            "date": people._cell(day, day or None, src),
            "direction": people._cell("Sent" if r["mine"] else "Received", "sent" if r["mine"] else "received", src),
            "from": people._cell(people._addr(r["sender_name"], r["sender_email"]), None, src),
            "to": people._cell(_short(r["to_text"]), None, src),
            "subject": people._cell((r["subject"] or "").strip() or "(no subject)", None, src),
            "attachments": people._cell("; ".join(names), len(names), src) if names
            else {"v": "", "norm": 0, "src": src, "also": [], "flag": "ok"},
            "cc": people._cell(_short(r["cc_text"]), None, src),
            "folder": people._cell(r["folder"] or "", None, src),
        }
        rows.append(Row(row_id=0, row_key=f"mail:{r['id']}", anchored=True, info={"kind": "mails", "cells": cells}))
    return rows, people.item_metas(conn, [r["id"] for r, _ in picked])


def _short(text: str | None, limit: int = 400) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _attachments(conn, ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        for item_id, name in conn.execute(f"SELECT item_id, filename FROM attachments WHERE inline = 0 AND "
                                          f"item_id IN ({marks}) ORDER BY item_id, position", chunk):
            if name:
                out.setdefault(item_id, []).append(name)
    return out


# --------------------------------------------------------------------------------------------- words

def who_text(info: dict, plan: Plan) -> str:
    """"Rhea Castellan <rhea@bluepeak.com>", "Northwind (northwindbank.com)", or the words typed."""
    who = info.get("who") or {}
    name, email = who.get("name") or "", who.get("email") or ""
    if who.get("domain") and not email:
        return f"{name} ({who['domain']})"
    if name and email:
        return f"{name} <{email}>"
    return name or email or (plan.person or "")


def headline(info: dict, plan: Plan) -> str:
    """The answer in one sentence: "17 emails we sent to Rhea Castellan <rhea@…> from 2023-10-02 to 2024-05-08,
    about invoice." Dates stay ISO; the page shows them in the viewer's format."""
    if info.get("not_found"):
        return f"No one called {info['not_found']} was found in this mailbox, so no emails were listed."
    n = int(info.get("count") or 0)
    noun = "email" if n == 1 else "emails"
    who = who_text(info, plan)
    verb = {"sent": "we sent", "received": "we received"}.get(plan.direction, "")
    if who:
        link = {"sent": f"{verb} to {who}", "received": f"{verb} from {who}"}.get(plan.direction, f"with {who}")
    else:
        link = verb
    text = f"{n:,} {noun}" + (f" {link}" if link else "")
    if plan.date_from and plan.date_to and plan.date_from == plan.date_to:
        text += f" on {plan.date_from}"
    elif plan.date_from and plan.date_to:
        text += f" from {plan.date_from} to {plan.date_to}"
    elif plan.date_from:
        text += f" since {plan.date_from}"
    elif plan.date_to:
        text += f" until {plan.date_to}"
    if plan.extra_terms:
        text += " that mention " + " and ".join(f"“{t}”" for t in plan.extra_terms)
    text += "."
    if n == 0:
        return "I found no " + text[len("0 "):]          # "I found no emails we sent to …"
    if info.get("cut"):
        text += f" The newest {MAX_MAILS:,} are listed."
    return text
