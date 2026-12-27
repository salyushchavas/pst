"""What a result rests on, in one line under it: how many lines of how many files and emails, from when to when, the newest one, and
whether they came in emails of our own people or of others.

A number alone says none of this, and the AI took it for more than it was: invoices we sent and invoices sent to us in one total, an
old list told as how things stand, 40 lines of 12 documents as 40 invoices. The line is made by code from the rows' own references (or, for a
total that keeps none, from the rows the query reads); where they cannot be told it says nothing, and never guesses."""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Iterable

from . import filerows, indexdb

HEAD = "What it rests on: "
MIXED = " in emails of our own people (who also pass on what others wrote) and "
TWO_SETS = ("The RESULT rests on files that our own people sent and on files that others did (its last line). What we send out and what is sent to us, such as "
            "invoices, are two sets and never one total: keep to the one the question is about, and tell the user which it is and as of which day.")
MAX_REFS = 20_000
MAX_NAME = 80
_VIEW = re.compile(r"\b(?:from|join)\s+([a-z_]\w*)(?:\s+(?:as\s+)?(?!(?:where|join|left|right|inner|outer|full|cross|on|group|order|limit|natural|using|having|window)\b)([a-z_]\w*))?", re.I)
_LINES = frozenset(("sheet_records", "sheet_rows", "file_records", "pdf_records"))
_SOURCED = _LINES | {"pdf_tables", "pdf_fields", "emails", "attachments", "files", "sheet_tables", "sheets", "sheet_cells"}


def refs_of(rows: Iterable, most: int = MAX_REFS) -> set[str]:
    """The references of saved rows; an empty set when there are more than can be counted (never a part of them as if it were all)."""
    out: set[str] = set()
    for r in rows:
        out.update(x for x in r.src if isinstance(x, str) and x[:2] in ("e:", "f:", "s:"))
        if len(out) > most:
            return set()
    return out


def refs_read(conn: sqlite3.Connection, query: str) -> set[str]:
    """The references of the rows a query adds up or counts, when it is one SELECT over the dataset's own views; an empty set otherwise."""
    flat = filerows.top_level(query)
    m = re.match(r"\s*select\b.*?\bfrom\b(?P<rest>.*?)(?=\b(?:group\s+by|having|order\s+by|limit|window)\b|;|\Z)", flat, re.I | re.S)
    if not m or filerows._SET.search(flat):
        return set()
    views = [(v.group(1).lower(), v.group(2) or v.group(1)) for v in _VIEW.finditer("from " + m.group("rest"))]
    lined = [a for v, a in views if v in _LINES] or [a for v, a in views if v in _SOURCED][:1]
    if not lined:
        return set()
    out: set[str] = set()
    try:
        for alias in lined[:2]:
            for (src,) in conn.execute(f"SELECT DISTINCT {alias}._src FROM {query[m.start('rest'):m.end('rest')]} LIMIT {MAX_REFS + 1}"):
                got = json.loads(src) if str(src or "").startswith("[") else [src]
                out.update(x for x in got if isinstance(x, str))
                if len(out) > MAX_REFS:
                    return set()
    except (sqlite3.Error, ValueError):
        return set()
    return out


def _n(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def label(conn: sqlite3.Connection, refs: set[str], counts_rows: bool = False, mail: str = "") -> str:
    """The line, "" when there is nothing to say. counts_rows: the query counts rows. mail: the attached mailbox's name in conn, with its dot."""
    if not refs:
        return ""
    emails = {int(r[2:]) for r in refs if r.startswith("e:") and r[2:].isdigit()}
    lines = {r for r in refs if r.startswith("s:")}
    blobs = {r.split(":")[1] for r in refs if r[:2] in ("f:", "s:")}
    kinds: dict[str, int] = {}
    days: list[tuple[str, str]] = []            # (day, file name)
    ours = theirs = 0
    try:
        files = conn.execute(f"SELECT blob, filename, lower(ext), d, direction FROM (SELECT a.blob, a.filename, a.ext, substr(i.date, 1, 10) AS d, i.direction, "
                             f"row_number() OVER (PARTITION BY a.blob ORDER BY i.date, i.id) AS k FROM {mail}attachments a JOIN {mail}items i ON i.id = a.item_id "
                             f"WHERE a.blob IN (SELECT value FROM json_each(?)) AND {indexdb.eligible_sql('i')}) WHERE k = 1",
                             (json.dumps(sorted(blobs)),)).fetchall() if blobs else []
        sent = conn.execute(f"SELECT substr(date, 1, 10), direction FROM {mail}items WHERE id IN (SELECT value FROM json_each(?))",
                            (json.dumps(sorted(emails)),)).fetchall() if emails else []
    except sqlite3.Error:
        return ""
    for _b, name, ext, day, direction in files:
        kind = "PDF file" if ext == "pdf" else "spreadsheet" if ext in ("xlsx", "xls", "xlsm", "xlsb", "csv", "tsv", "ods") else "other file"
        kinds[kind] = kinds.get(kind, 0) + 1
        if day:
            days.append((day, str(name or "")))
        ours, theirs = ours + (direction in ("sent", "internal")), theirs + (direction == "external")
    if not files and not sent:
        return ""
    parts = [_n(kinds[k], k) for k in ("PDF file", "spreadsheet", "other file") if k in kinds]
    said = (_n(len(lines), "line") + " of " if lines else "") + _and(parts) if parts else ""
    if sent:
        said = " and ".join(x for x in (said, _n(len(sent), "email")) if x)
        if not files:
            ours, theirs = sum(d in ("sent", "internal") for _t, d in sent), sum(d == "external" for _t, d in sent)
        days += [(t, "") for t, _d in sent if t]
    if days:
        first, (last, name) = min(days)[0], max(days)
        said += f"; {'it came' if len(files) + len(sent) == 1 else 'they came'} by email " + (f"on {last}" if first == last else f"from {first} to {last}")
        if name and len(files) > 1 and first != last:
            said += f", the newest \"{' '.join(name.split())[:MAX_NAME]}\"".replace("<", "(").replace(">", ")")
    if ours and theirs:
        said += f"; {ours:,} came{MIXED}{theirs:,} in emails of others"
    elif ours or theirs:
        said += "; in emails of " + ("our own people (who also pass on what others wrote)" if ours else "others")
    if counts_rows and len(lines) > len(blobs):
        said += f". A count of its rows counts lines, not the {len(blobs):,} document{'s' if len(blobs) != 1 else ''} they stand in"
    return HEAD + said + "."


__all__ = ["HEAD", "MIXED", "TWO_SETS", "label", "refs_of", "refs_read"]
