"""One row for each PDF that is a document of its own (an invoice, a quote, an order, a receipt, a credit): its number, its OWN date, what it comes to,
who it is made out to, who emailed it first, and which other files are the same document in another version.

Read by code from what pdftables.py found (labels and values as the page writes them), so a question about such documents does not have to guess
which of forty labels is the date, nor take the day of the email for the day of the document, nor the one it is made out to for the one it is from.
What a page does not say is NULL here, never guessed. Versions are named, never chosen: whether the later one replaces the earlier is for whoever
reads them. Nothing here knows a business: only the words documents of every trade carry."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from . import values
from .prompts import quoted
from .textutil import fold

KINDS = (("credit note", r"credit\s+(?:note|memo)|\bcredit\b(?=.{0,20}\b(?:no|number|#))"), ("receipt", r"\breceipts?\b"), ("quote", r"\bquot(?:e|es|ation)\b|\bestimate\b|\bproposal\b"),
         ("invoice", r"\binvoices?\b|\binv\b|\bbill\s*(?:no|number|#)|\btax\s+invoice\b"), ("order", r"\bpurchase\s+order\b|\border\s+(?:confirmation|form)\b|\bwork\s+order\b"),
         ("statement", r"\bstatement\b"))
_NUMBER = re.compile(r"(?:^|\b)(?:invoice|inv|bill|quote|quotation|estimate|receipt|credit(?: note| memo)?|statement|document|doc|order|p\.?\s?o\.?|purchase order|reference|ref|number|no)\b", re.I)
_FIRST_NUMBER = re.compile(r"\b(?:invoice|inv|bill|quote|quotation|estimate|receipt|credit|statement|document)\b", re.I)
_NO_NUMBER = re.compile(r"\b(?:date|day|due|total|amount|to|account|acct|a/c|phone|tel|fax|tax|vat|gst|ein|terms?|period|page|customer|client|your|bank|routing|address|name|contact|hours|by|for)\b", re.I)
_DATE = re.compile(r"\bdated?\b|\bissued(?:\s+on)?\b", re.I)
_OTHER_DATE = re.compile(r"\b(?:due|start|end|begin\w*|pay(?:ment|roll)?|paid|birth|deliver\w*|ship\w*|order|expir\w*|valid|period|from|to|until|signed|check|effective|service|print\w*|hire|due\s*by|return|visit|departure|arrival)\b", re.I)
_TOTAL = (re.compile(r"\b(?:grand|invoice|total)\s+total\b|\btotal\s+(?:invoice|amount|due|payable)\b(?!\s+before)|^total(?:\s*\(?[a-z]{3}\)?)?$|\bnet\s+payable\b", re.I),
          re.compile(r"\bamount\s+(?:due|payable|to\s+pay)\b|\btotal\s+to\s+pay\b", re.I), re.compile(r"^(?:total\s+)?credit(?:\s+total)?$|^refund$", re.I), re.compile(r"\bbalance(?:\s+due)?\b", re.I))
_NO_TOTAL = re.compile(r"\b(?:sub|tax|vat|gst|hours?|qty|quantity|before|paid|previous|limit|days?)\b", re.I)
_BILLED = re.compile(r"^(?:bill(?:ed)?\s*to|invoice(?:d)?\s+to|sold\s+to|customer|client|to|buyer|for)$", re.I)
_REVISED = re.compile(r"\b(?:revis(?:ed|ion)|correct(?:ed|ion)|amend(?:ed|ment)|replac(?:es|ed|ement|ing)|supersed(?:es|ed)|updated|cancel(?:s|led|ed)|void(?:ed)?|duplicate|final)\b|\bv(?:er(?:sion)?)?[\s._-]?\d{1,2}\b", re.I)
_NAME_NOISE = re.compile(r"\b(?:revis(?:ed|ion)|correct(?:ed|ion)|amended|updated|new|final|copy|duplicate|signed|draft|void|v(?:er(?:sion)?)?[\s._-]?\d{1,2}|\(\d{1,2}\))(?=\W|$)|\(\d{1,2}\)", re.I)
_CODE = re.compile(r"(?=[\w./-]*\d)[A-Za-z0-9][\w./-]{1,30}")
_HEADED = re.compile(r"(?:^|\n)[ \t]*(?:tax[ \t]+|credit[ \t]+|corrected[ \t]+|revised[ \t]+|sales[ \t]+)?(?:invoice|quote|quotation|estimate|receipt|note|memo|order|statement|bill)"
                     r"[ \t]*(?:number|no\b\.?|#)?[ \t]*[:#]?[ \t]*((?=[\w./-]*\d)[A-Z0-9][\w./-]{1,30})[ \t]*(?:\n|$|[ \t]{2,}|[(,;])", re.I)
_DATE_LINE = re.compile(r"(?m)^[ \t]*((?:invoice[ \t]+|issue[ \t]+|bill[ \t]+)?date(?:[ \t]+of[ \t]+issue)?|dated|issued(?:[ \t]+on)?)[ \t]*:?[ \t]+(\S.{4,24}?)[ \t]*$", re.I)
_TOTAL_LINE = re.compile(r"(?m)^[ \t]*((?:grand[ \t]+|invoice[ \t]+)?total(?:[ \t]+(?:due|amount|payable))?|amount[ \t]+(?:due|payable)|balance(?:[ \t]+due)?)[ \t]*:?[ \t]+"
                         r"((?:[A-Z]{3}[ \t]*)?[$€£₹]?[ \t]*\d[\d,. ]*(?:[ \t]*[A-Z]{3})?)[ \t]*$", re.I)
HEAD_CHARS = 1200
TEXT_CHARS = 20_000

SCHEMA = ("CREATE TABLE doc_heads(blob TEXT PRIMARY KEY, kind TEXT, number TEXT, number_key TEXT, doc_date TEXT, date_as_written TEXT, total TEXT, total_label TEXT, "
          "billed_to TEXT, letterhead TEXT, sent_by TEXT, direction TEXT, item_id INTEGER, family TEXT, version INTEGER, versions INTEGER, said TEXT);")


def _code(value: str) -> str:
    """A document's number from what stands behind its label, whole: "2025 / 03 / 17" is one number, not the year 2025. '' when it is none."""
    value = value.strip(" #:,;")
    parts = value.split(" ")
    if len(value) > 40 or not parts[0] or re.fullmatch(r"[$€£₹]?\s*\d{1,3}(?:,\d{3})*\.\d\d", value):
        return ""
    if len(parts) > 1 and all(re.fullmatch(r"[A-Za-z]{0,6}[\d/_.-]+", x) for x in parts):
        return value
    m = _CODE.fullmatch(parts[0].strip("#:,;"))
    return m.group(0) if m else ""


@dataclass(slots=True)
class Head:
    blob: str
    kind: str = ""
    number: str = ""
    doc_date: str = ""
    date_as_written: str = ""
    total: str = ""
    total_label: str = ""
    billed_to: str = ""
    letterhead: str = ""
    said: str = ""


def _line(s) -> str:
    return " ".join(str(s or "").split())


def _label(s) -> str:
    return re.sub(r"[\s:.#]+$", "", _line(s))


def key_of(number: str) -> str:
    """A document's number as it is compared: "INV-2207" and "inv 2207" are one."""
    return re.sub(r"^(?:invoice|inv|bill|quote|receipt|no|number)(?=\d)", "", re.sub(r"[\W_]+", "", fold(number)))


def head_of(blob: str, fields: list[tuple[int, str, str]], text: str, file_name: str) -> Head | None:
    """What a PDF says of itself. fields: (page from 0, label, value), in the page's order. None for one that is no such document: it
    names no kind, or states neither a number of its own with a date or a total, nor both of those."""
    top = "\n".join(str(text or "")[:HEAD_CHARS].splitlines()[:30])
    h = Head(blob)
    first = [(_label(l), _line(v)) for page, l, v in fields if page == 0] or [(_label(l), _line(v)) for _p, l, v in fields]
    raw = [(_line(l), _line(v)) for page, l, v in fields if page == 0] or [(_line(l), _line(v)) for _p, l, v in fields]
    # its number: a label of such a document first, else a plain "No." or "#"
    for want in (_FIRST_NUMBER, _NUMBER, re.compile(r"^#$")):
        for (label, value), (whole, _v) in zip(first, raw):
            if want.search(label or whole) and not _NO_NUMBER.search(label) and (code := _code(value)):
                h.number = code
                break
        if h.number:
            break
    if not h.number:                    # "INVOICE OF-90152" as a heading, not as label and value
        for m in _HEADED.finditer(top):
            if not values.to_date(m.group(1)) and any(ch.isdigit() for ch in m.group(1)):
                h.number = m.group(1).rstrip(".-/_")
                break
    dates = [(label, value) for label, value in first if _DATE.search(label) and not _OTHER_DATE.search(label) and values.to_date(value)]
    dates.sort(key=lambda x: not re.search(r"\b(?:invoice|bill|issue[d]?|quote|receipt|statement|document)\b", x[0], re.I))
    if not dates:                       # "DATE 02/09/2026" on a line of its own, without a colon
        dates = [(m.group(1), m.group(2)) for m in _DATE_LINE.finditer(top) if values.to_date(m.group(2))]
    if dates:
        h.date_as_written = dates[0][1][:40]
        h.doc_date = values.to_date(dates[0][1]) or ""
    for want in _TOTAL:
        got = [(label, _line(v)) for (_p, l, v) in fields if want.search(label := _label(l)) and not _NO_TOTAL.search(label) and values.to_number(_line(v)) is not None]
        if got:
            h.total_label, h.total = got[-1][0][:40], got[-1][1][:40]       # the last page's: a running total stands before it
            break
    if not h.total:
        got = [m for m in _TOTAL_LINE.finditer(str(text or "")) if values.to_number(m.group(2)) is not None]
        if got:
            h.total_label, h.total = _line(got[-1].group(1))[:40], _line(got[-1].group(2))[:40]
    for label, value in first:
        if _BILLED.match(label) and re.search(r"[^\W\d_]{2}", value) and not values.to_date(value):
            h.billed_to = value[:120]
            break
    where = f"{file_name}\n{top}"
    kinds = [(re.search(p, x, re.I | re.S), n) for x in (" ; ".join(l for l, _v in raw), top, file_name) for n, p in KINDS]
    h.kind = next((n for m, n in kinds if m), "")
    lines = [_line(x) for x in top.splitlines()]
    lines = [x for x in lines if re.search(r"[^\W\d_]{2}", x) and not re.fullmatch(r"(?:tax)?(?:invoice|creditnote|quote|quotation|receipt|statement|purchaseorder|page\d+.*)", x.replace(" ", ""), re.I)
             and not re.match(r"(?:sub\s*)?total\b|balance\b|amount\b", x, re.I)]
    h.letterhead = "; ".join(lines[:2])[:140]
    h.said = ", ".join(dict.fromkeys(m.group(0).lower() for m in _REVISED.finditer(re.sub(r"[_.]+", " ", where))))[:80]
    if not h.kind or not (h.number and (h.doc_date or h.total) or h.doc_date and h.total):
        return None
    return h


def _stem(name: str) -> str:
    """A file's name without what tells one version of it from another ("OF-90152 corrected.pdf", "OF-90152 (2).pdf")."""
    s = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name or "")
    return re.sub(r"[\W_]+", "", _NAME_NOISE.sub(" ", re.sub(r"_+", " ", s)).casefold())


def _one_firm(x: tuple[Head, dict], y: tuple[Head, dict]) -> bool:
    """Whether two documents of one number come from one firm. The sending address alone does not say it: many firms' invoices are mailed by one
    billing service."""
    a, b = (re.sub(r"[\W_]+", "", fold(h.letterhead))[:18] for h, _at in (x, y))
    if a and a == b:
        return True
    if x[1]["who"].lower() == y[1]["who"].lower() or x[1]["domain"] == y[1]["domain"] and _stem(x[1]["name"]) == _stem(y[1]["name"]):
        return True
    return bool(x[0].doc_date and x[0].total and x[0].doc_date == y[0].doc_date and values.to_number(x[0].total) == values.to_number(y[0].total))


def store(db: sqlite3.Connection, mail: str = "m.", eligible: str = "1") -> int:
    """Fills doc_heads from doc_fields. db: the index being built, the mailbox attached under `mail`."""
    db.execute("DELETE FROM doc_heads")
    heads: list[tuple[Head, dict]] = []
    texts = "SELECT d.blob, x.filename, substr(x.text, 1, ?) FROM doc_files d LEFT JOIN att_text x ON x.blob = d.blob WHERE d.same_as IS NULL ORDER BY d.first_at, d.blob"
    for blob, name, text in db.execute(texts, (TEXT_CHARS,)).fetchall():
        h = head_of(blob, db.execute("SELECT tab, label, value FROM doc_fields WHERE blob = ? ORDER BY tab, n LIMIT 1500", (blob,)).fetchall(), text or "", name or "")
        if h is None:
            continue
        first = db.execute(f"SELECT i.id, i.sender_name, i.sender_email, i.direction, i.date FROM {mail}attachments a JOIN {mail}items i ON i.id = a.item_id WHERE a.blob = ? AND "
                           f"{eligible} ORDER BY i.date, i.id LIMIT 1", (blob,)).fetchone()
        if first is None:
            continue
        email = str(first[2] or "").lower()
        who = f"{_line(first[1])} <{email}>" if first[1] and email and first[1] != email else _line(first[1]) or email
        heads.append((h, {"item": first[0], "who": who[:160], "domain": email.rpartition("@")[2] or email, "direction": first[3] or "", "name": name or "", "date": str(first[4] or "")}))
    # one document in several versions: the same number, from the same firm (its letterhead or its sender), or the same file name but for "corrected"
    up = list(range(len(heads)))

    def find(k: int) -> int:
        while up[k] != k:
            up[k] = up[up[k]]
            k = up[k]
        return k
    by: dict[tuple, list[int]] = defaultdict(list)
    for k, (h, at) in enumerate(heads):
        if key := key_of(h.number):
            if len(key) >= 3 or not key.isdigit():
                by[("n", h.kind, key)].append(k)
        stem = _stem(at["name"])
        if len(stem) >= 4 and any(ch.isdigit() for ch in stem):
            by[("f", at["domain"], stem)].append(k)
    for group_key, ks in by.items():
        for a in range(1, len(ks)):
            for b in range(a):
                x, y = heads[ks[a]], heads[ks[b]]
                same_firm = _one_firm(x, y)
                other_number = group_key[0] == "f" and x[0].number and y[0].number and key_of(x[0].number) != key_of(y[0].number)
                if same_firm and not other_number:
                    i, j = find(ks[a]), find(ks[b])
                    up[max(i, j)] = min(i, j)
                    break
    families: dict[int, list[int]] = defaultdict(list)
    for k in range(len(heads)):
        families[find(k)].append(k)
    rows = []
    for root, ks in families.items():
        ks.sort(key=lambda k: (heads[k][1]["date"], heads[k][0].doc_date, k))
        for v, k in enumerate(ks, 1):
            h, at = heads[k]
            rows.append((h.blob, h.kind or None, h.number or None, key_of(h.number) or None, h.doc_date or None, h.date_as_written or None, h.total or None, h.total_label or None,
                         h.billed_to or None, h.letterhead or None, at["who"] or None, at["direction"] or None, at["item"], heads[root][0].blob, v, len(ks), h.said or None))
    db.executemany(f"INSERT INTO doc_heads VALUES({','.join('?' * 17)})", rows)
    return len(rows)


# ------------------------------------------------------------------------------------------------- what is told of them

def _q(s, n: int = 60) -> str:
    return quoted(_line(s), n)


def _one(r: sqlite3.Row) -> str:
    said = f", says {_q(r['said'], 50)}" if r["said"] else ""
    return (f"@{r['att']} {_q(r['file'], 70)}" + (f" dated {r['doc_date']}" if r["doc_date"] else "") + (f", total {_line(r['total'])[:24]}" if r["total"] else "")
            + f" (emailed {r['day']}){said}")


_ROWS = ("SELECT h.*, x.filename AS file, substr(d.first_at, 1, 10) AS day, (SELECT min(a.id) FROM {mail}attachments a WHERE a.blob = h.blob AND a.item_id = h.item_id) AS att "
         "FROM ix.doc_heads h JOIN ix.doc_files d ON d.blob = h.blob LEFT JOIN ix.att_text x ON x.blob = h.blob ")


def has(conn: sqlite3.Connection) -> bool:
    try:
        return conn.execute("SELECT 1 FROM ix.sqlite_master WHERE name = 'doc_heads'").fetchone() is not None
    except sqlite3.Error:
        return False


def others(conn: sqlite3.Connection, blob: str) -> str:
    """The other versions of a document, each with its date, total and day; "" when there is none."""
    if not has(conn):
        return ""
    return "; ".join(_one(r) for r in _dicts(conn, _ROWS + "WHERE h.family = (SELECT family FROM ix.doc_heads WHERE blob = ?) AND h.blob <> ? ORDER BY d.first_at LIMIT 4", (blob, blob)))


def beside(conn: sqlite3.Connection, blob: str, item: int, opened: set[int]) -> tuple[list[str], bool, list[int]]:
    """What stands beside one opened document: its own date where the email is of another month, its other versions, and the other documents of
    the email that brought it: (the lines, whether there are versions, the ids named)."""
    if not has(conn):
        return [], False, []
    out, ids = [], []
    this = _dicts(conn, _ROWS + "WHERE h.blob = ?", (blob,))
    if this and this[0]["doc_date"] and this[0]["day"] and this[0]["doc_date"][:7] != this[0]["day"][:7]:
        out.append(f"This document's own date is {this[0]['doc_date']}; it was emailed {this[0]['day']}")
    versions = _dicts(conn, _ROWS + "WHERE h.family = (SELECT family FROM ix.doc_heads WHERE blob = ?) AND h.blob <> ? ORDER BY d.first_at LIMIT 6", (blob, blob))
    if versions:
        out.append("Other versions of this document (the same number or name): " + "; ".join(_one(r) + (", read before" if r["att"] in opened else "") for r in versions))
        ids += [r["att"] for r in versions]
    known = {r["blob"] for r in versions} | {blob}
    with_it = [r for r in conn.execute("SELECT a.id, a.filename, a.blob FROM attachments a JOIN ix.doc_heads h ON h.blob = a.blob WHERE a.item_id = ? AND a.inline = 0 ORDER BY a.position "
                                       "LIMIT 40", (item,)).fetchall() if r[2] not in known and r[0] not in opened]
    if with_it:
        out.append(f"The same email brings {len(with_it)} more document{'s' if len(with_it) > 1 else ''}, not opened: " + ", ".join(f"@{r[0]} {_q(r[1], 70)}" for r in with_it[:8])
                   + (f" and {len(with_it) - 8} more" if len(with_it) > 8 else ""))
        ids += [r[0] for r in with_it[:8]]
    return out, bool(versions), [int(i) for i in ids if i is not None]


def kinds(conn: sqlite3.Connection) -> list[str]:
    """How many documents of each kind there are, by who emailed them: "268 invoices (120 from outside, 148 by the user's own side), 95 of them later versions of another"."""
    if not has(conn):
        return []
    out = []
    for kind, n, got, sent, later in conn.execute("SELECT kind, count(*), sum(direction = 'external'), sum(direction <> 'external'), sum(version > 1) FROM ix.doc_heads GROUP BY kind "
                                                  "ORDER BY 2 DESC LIMIT 6"):
        parts = [f"{got:,} from outside" if got else "", f"{sent:,} by the user's own side" if sent else ""]
        out.append(f"{n:,} {kind}{'' if n == 1 else 's'}" + (f" ({', '.join(p for p in parts if p)})" if any(parts) else "") + (f", {later:,} of them later versions of another" if later else ""))
    return out


def _dicts(conn: sqlite3.Connection, sql: str, args, mail: str = "main.") -> list[dict]:
    cur = conn.execute(sql.replace("{mail}", mail), args)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, tuple(r))) for r in cur.fetchall()]


# columns in which two copies of one document may differ: a query that names one asks about the copies or their files
_OF_A_COPY = re.compile(r"\b(?:repeat|versions?|family|said|file_id|file_name|file_date|email_id)\b", re.I)
_ADDS = re.compile(r"\b(?:count|sum|avg|total)\s*\(", re.I)
_SAME = ("kind", "number", "letterhead", "billed_to", "sent_by", "direction")


def once(query: str) -> str:
    """The condition under which a row of pdf_documents is left out of a query that counts or adds them up: a copy of an earlier
    one, with the same number, issuer, date and total, that the query itself cannot tell from it (each column it names is the
    same in both), so no filter of it can want the one and not the other. "" where the query does not add up, or asks about
    the copies."""
    bare = re.sub(r"'(?:[^']|'')*'", "''", query)
    if not re.search(r"\bpdf_documents\b", bare, re.I) or not _ADDS.search(bare) or _OF_A_COPY.search(bare):
        return ""
    same = "".join(f" AND p.{c} IS h.{c}" for c in _SAME if re.search(rf"\b{c}\b", bare, re.I))
    return ("EXISTS (SELECT 1 FROM ix.doc_heads p WHERE p.family = h.family AND p.version < h.version AND p.total = h.total "
            f"AND p.doc_date IS h.doc_date{same})")


def left_out(conn: sqlite3.Connection, query: str, blobs: set[str]) -> str:
    """What a count or a sum says of the copies it left out (once): how many, among the documents it read. blobs: those; none when that cannot be told."""
    if not (copy := once(query)) or not has(conn):
        return ""
    of = "" if not blobs else " AND EXISTS (SELECT 1 FROM ix.doc_heads k WHERE k.family = h.family AND k.total = h.total AND k.doc_date IS h.doc_date AND k.blob IN (SELECT value FROM json_each(?)))"
    n = conn.execute(f"SELECT count(*) FROM ix.doc_heads h WHERE {copy}{of}", (json.dumps(sorted(blobs)),) if blobs else ()).fetchone()[0]
    if not n:
        return ""
    if not blobs:
        return "\nA document emailed again unchanged (the same number, date and total) is counted once here."
    return (f"\nEach document is counted once: {n:,} {'copies' if n > 1 else 'copy'} emailed again unchanged (the same number, date and total) "
            f"{'are' if n > 1 else 'is'} not added a second time.")


VERSIONS_NOTE = ("One of these documents stands in several versions. The later may replace the earlier, may only repeat it, or two may stand for one that was split: read each version and "
                 "the words of the email that sent it before you say what holds; never count each version as one more, nor take the newest for right only because it is.")


def told(conn: sqlite3.Connection, blobs: set[str], mail: str = "mail.") -> str:
    """For a query's documents: those that are there in several versions, and those whose own date is of another month than their email."""
    if not blobs or not has(conn):
        return ""
    rows = _dicts(conn, _ROWS + "WHERE h.blob IN (SELECT value FROM json_each(?)) ORDER BY h.family, h.version", (json.dumps(sorted(blobs)),), mail)
    said = []
    families: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r["versions"] > 1:
            families[r["family"]].append(r)
    if families:
        # one that was only sent again, with the same number, date and total, is settled here: only what differs has to be read
        looks: dict[str, set] = defaultdict(set)
        for fam, day, total in conn.execute("SELECT h.family, h.doc_date, h.total FROM ix.doc_heads h WHERE h.family IN (SELECT value FROM json_each(?))",
                                            (json.dumps(sorted(families)),)):
            looks[fam].add((day, total or object()))               # one whose total was not found is like no other
        again = [f for f in families.values() if len(f) > 1 and len({(r["doc_date"], r["total"]) for r in f}) < len(f) and all(r["total"] for r in f)]
        if again:
            extra = sum(len(f) - len({(r["doc_date"], r["total"]) for r in f}) for f in again)
            said.append(f"{len(again):,} document{'s were' if len(again) > 1 else ' was'} emailed more than once unchanged (the same number, date and total), so {extra:,} of these rows only "
                        "repeat another: count each document once (pdf_documents WHERE repeat = 0). There is nothing to read or to ask about that.")
        families = {k: f for k, f in families.items() if len(looks[k]) > 1}
        both = [f for f in families.values() if len(f) > 1 and len({(r["doc_date"], r["total"]) for r in f}) > 1 or len(f) > 1 and not all(r["total"] for r in f)]
        text = "; ".join(f"number {_line(f[0]['number'] or '?')[:30]}: " + " and ".join(_one(r) for r in f[:3]) for f in both[:3])
        alone = [f[0] for f in families.values() if len(f) == 1]
        if both:
            said.append(f"{len(both):,} document{'s are' if len(both) > 1 else ' is'} in these rows in more than one version ({text}{'; …' if len(both) > 3 else ''}). {VERSIONS_NOTE} Then tell the user which was counted.")
        if alone:
            said.append(f"Of {len(alone):,} of these documents another version is not in the rows (" + ", ".join(f"{_q(r['file'], 60)}" for r in alone[:4]) + "): pdf_documents with its number shows it.")
    moved = [r for r in rows if r["doc_date"] and r["day"] and r["doc_date"][:7] != r["day"][:7]]
    if moved:
        said.append(f"{len(moved):,} of {len(rows):,} documents bear a date of another month than the email that brought them (such as {_one(moved[0])}): their own date is doc_date, file_date "
                    "is only when it came. A question about a period of work or service means the period the document is for, where it states one (pdf_fields, its rows, its file name); "
                    "one about when it was issued means its own date.")
    return " ".join(said)


__all__ = ["Head", "SCHEMA", "VERSIONS_NOTE", "beside", "has", "head_of", "key_of", "kinds", "left_out", "once", "others", "store", "told"]
