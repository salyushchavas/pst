"""What a result rests on, in one line under it: how many lines of how many files and emails, from when to when, the newest one, and
whether they came in emails of our own people or of others.

A number alone says none of this, and the AI took it for more than it was: invoices we sent and invoices sent to us in one total, an
old list told as how things stand, 40 lines of 12 documents as 40 invoices. The line is made by code from the rows' own references (or, for a
total that keeps none, from the rows the query reads); where they cannot be told it says nothing, and never guesses."""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from itertools import combinations
from typing import Iterable

from . import filerows, indexdb, prompts

HEAD = "What it rests on: "
MIXED = " in emails of our own people (who also pass on what others wrote) and "
TWO_SETS = ("The RESULT rests on files that our own people sent and on files that others did (its last line). What we send out and what is sent to us, such as "
            "invoices, are two sets and never one total: keep to the one the question is about, and tell the user which it is and as of which day.")
MAX_REFS = 20_000
MAX_NAME = 80
_VIEW = re.compile(r"\b(?:from|join)\s+([a-z_]\w*)(?:\s+(?:as\s+)?(?!(?:where|join|left|right|inner|outer|full|cross|on|group|order|limit|natural|using|having|window)\b)([a-z_]\w*))?", re.I)
_LINES = frozenset(("sheet_records", "sheet_rows", "file_records", "pdf_records"))
_SOURCED = _LINES | {"pdf_tables", "pdf_fields", "pdf_documents", "emails", "attachments", "files", "sheet_tables", "sheets", "sheet_cells"}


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


# -------------------------------------------------------------------------------------------------- a query that read no row
# What a query that read no row means. SQLite answers "how much did we pay them" over no row at all with one row that says 0 or nothing, and that was told as the finding "you paid them $0". Three things look the same there and are not: nothing of the kind is in the data (a real none), the condition looks in the wrong field or for the wrong words, and the data was never read. This module tells them apart by asking the same data again: with each condition left out in turn, and where the words of the conditions do stand. It decides nothing and changes no result: it is said beside it.
MOST_CONDITIONS = 8
MOST_WORDS = 4
_LITERAL = re.compile(r"'((?:[^']|'')*)'")
_AGGREGATE = re.compile(r"\b(?:sum|total|avg|count|min|max|group_concat|src_union)\s*\(", re.I)
_DATED = re.compile(r"^[%_]*\d{4}(?:-\d{2}){0,2}[%_T:\d-]*$")

NO_ROW = "No row was read: the {what} above adds up and counts nothing. By itself it is no finding: not an amount, not a count, not \"none\" (the app's note says what it can be)."


@dataclass
class Empty:
    result: str         # said in the RESULT
    note: str           # the app's own note: what to do


def is_empty(conn: sqlite3.Connection, query: str, info, parts) -> bool:
    """Whether the query read no row. parts: workspace._of_select(query)."""
    if info is None:
        return False
    if int(info.n_rows) == 0:
        return True
    if int(info.n_rows) != 1 or parts is None or not _AGGREGATE.search(filerows._bare(parts[1])) or re.search(r"\bgroup\s+by\b", filerows.top_level(parts[3]), re.I):
        return False
    try:
        return conn.execute(f"{parts[0]}SELECT NOT EXISTS (SELECT 1 FROM {parts[2]})").fetchone()[0] == 1
    except (sqlite3.Error, sqlite3.Warning):
        return False


def _conditions(rest: str) -> tuple[str, list[str]]:
    """FROM and its joins, and the conditions of the WHERE that must all hold, each whole."""
    flat = filerows.top_level(rest)
    m = re.search(r"\bwhere\b", flat, re.I)
    if not m:
        return rest, []
    out, depth, start, k, between = [], 0, m.end(), m.end(), 0
    while k < len(flat):
        c = flat[k]
        depth += {"(": 1, ")": -1}.get(c, 0)
        word = re.match(r"\b(between|and|or|case|end)\b", flat[k:k + 8], re.I) if depth == 0 and (k == 0 or not (flat[k - 1].isalnum() or flat[k - 1] == "_")) else None
        if word:
            w = word.group(1).lower()
            if w == "or":
                return rest[:m.start()], [rest[m.end():].strip()]        # one of several: only as a whole
            if w == "between":
                between += 1
            elif w == "and" and between:
                between -= 1
            elif w == "and":
                out.append(rest[start:k].strip())
                start = k + 3
            k += len(w)
            continue
        k += 1
    out.append(rest[start:].strip())
    return rest[:m.start()], [c for c in out if c]


def _rows_of(conn: sqlite3.Connection, before: str, source: str, conditions: list[str]) -> int | None:
    try:
        return int(conn.execute(f"{before}SELECT count(*) FROM {source}" + (" WHERE " + " AND ".join(f"({c})" for c in conditions) if conditions else "")).fetchone()[0])
    except (sqlite3.Error, sqlite3.Warning):
        return None


def _names_in(conditions: list[str]) -> list[str]:
    """The names and words the conditions look for: no date, no name of a column (cell(…, 'Amount')), no single letter."""
    out: list[str] = []
    for c in conditions:        # a doubled quote inside a text reads as two texts side by side: one way to read it, so nothing to try again
        c = re.sub(r"\bcell\s*\((?:[^()']|'[^']*')*\)", " ", c, flags=re.I)
        for raw in _LITERAL.findall(re.sub(r"\blabel\b[^']{0,40}(?:'[^']*'(?:\s*,)?\s*)+\)?", " ", c, flags=re.I)):
            w = " ".join(re.sub(r"[%_*]+", " ", raw.replace("''", "'")).split())
            if len(w) >= 3 and re.search(r"[^\W\d_]{2}|\d{3}", w) and not _DATED.match(raw) and w.casefold() not in (x.casefold() for x in out):
                out.append(w)
    return out[:MOST_WORDS]


def _like(w: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", w).replace(" ", "%") + "%"


def _stands(conn: sqlite3.Connection, w: str, quoted) -> list[str]:
    """Where in the data the words do stand, each with how much of it."""
    like, out = _like(w), []

    def ask(sql: str, *args):
        try:
            return conn.execute(sql, args).fetchall()
        except (sqlite3.Error, sqlite3.Warning):
            return []
    if rows := ask("SELECT label, count(DISTINCT file_id) AS n FROM pdf_fields WHERE value LIKE ? ESCAPE '\\' GROUP BY lower(label) ORDER BY n DESC LIMIT 4", like):
        out.append("in PDF fields " + ", ".join(f"{quoted(r[0])} ({r[1]:,} file{'' if r[1] == 1 else 's'})" for r in rows))
    for column, said in (("letterhead", "at the head of"), ("sent_by", "as who emailed"), ("billed_to", "as who is billed in")):
        if (n := (ask(f"SELECT count(*) FROM pdf_documents WHERE {column} LIKE ? ESCAPE '\\'", like) or [(0,)])[0][0]):
            out.append(f"{said} {n:,} PDF document{'' if n == 1 else 's'} (pdf_documents.{column})")
    if rows := ask("SELECT column_name, count(*) AS n, count(DISTINCT file_id) FROM sheet_cells WHERE value LIKE ? ESCAPE '\\' GROUP BY lower(column_name) ORDER BY n DESC LIMIT 4", like):
        out.append("in spreadsheet columns " + ", ".join(f"{quoted(r[0] or '?')} ({r[1]:,} row{'' if r[1] == 1 else 's'})" for r in rows))
    if (n := (ask("SELECT count(*) FROM files WHERE name LIKE ? ESCAPE '\\'", like) or [(0,)])[0][0]):
        out.append(f"in the names of {n:,} file{'' if n == 1 else 's'}")
    if (n := (ask("SELECT count(*) FROM people WHERE name LIKE ?1 ESCAPE '\\' OR email LIKE ?1 ESCAPE '\\'", like) or [(0,)])[0][0]):
        out.append(f"in the names or addresses of {n:,} {'person' if n == 1 else 'people'}")
    return out


def explain(conn: sqlite3.Connection, query: str, info, parts, quoted) -> Empty | None:
    """What to say of a query that read no row; None for one that read some. quoted: puts a name from the data in a note safely."""
    if not is_empty(conn, query, info, parts):
        return None
    result = NO_ROW.format(what="0 or empty value") if int(info.n_rows) else ""
    if parts is None:
        return Empty(result, "The query read no row. That can be a wrong name, column or date as well as a real none: look at what the columns hold before you say there is none.")
    before, _cols, rest, _tail = parts
    source, conditions = _conditions(rest)
    said, on_time, nowhere, alone, kept = [], [], [], [], 0
    if not conditions:
        there = _rows_of(conn, before, source, [])
        if there == 0 and not re.search(r"\bjoin\b|,", filerows.top_level(source), re.I):
            said.append("what it reads from holds no row at all")
        elif there == 0:
            said.append("the join matches no row: the two sides may write the key another way")
    elif len(conditions) <= MOST_CONDITIONS:
        whole = _rows_of(conn, before, source, [])
        if whole == 0:
            said.append("even without its conditions there is no row: what it reads from, or the join, holds none")
        else:
            short = [prompts.quoted(c, 110)[1:-1] for c in conditions]
            for k, c in enumerate(conditions):
                n = _rows_of(conn, before, source, conditions[:k] + conditions[k + 1:]) if len(conditions) > 1 else whole
                if n:
                    kept += 1
                    said.append(f"without {short[k]}: {n:,} row{'' if n == 1 else 's'}")
                    if any(_DATED.match(x) for x in _LITERAL.findall(c)):
                        on_time.append(k)
                own = _rows_of(conn, before, source, [c]) if len(conditions) > 1 else 0
                (nowhere if own == 0 else alone).append(short[k])
            if not said:
                said.append(f"{whole:,} rows without any of its conditions")
            if nowhere and len(conditions) > 1:
                said.append(f"not one row meets {' or '.join(nowhere)}, whatever the rest")
    places = []
    for w in _names_in(conditions or [rest]):
        at = _stands(conn, w, quoted)
        places.append(f"{quoted(w)} stands " + "; ".join(at) if at else f"{quoted(w)} stands in no PDF field, spreadsheet, file name or person of this mailbox (emails' own text: search)")
    note = "The query read no row at all" + (": " + "; ".join(said) if said else "") + ". " + (". ".join(places) + ". " if places else "")
    if conditions and len(alone) == len(conditions) and not on_time:
        note += ("Each condition is met by rows, all of them together by none: if these are the right fields for the question, that is a real none, and you may say so with where you looked.")
    elif on_time and len(on_time) == kept and len(nowhere) <= len(on_time):
        note += ("Only the time keeps the rows out: for that time there is none in these rows, and you may say so, with the time they do have. Check first that it is the date the question means "
                 "(a document's own, or the day it was sent).")
    else:
        note += ("So this is not yet \"none\" or \"0\": ask again in the field where the words stand, for the party the question means (who a document is from is its letterhead or its sender, who it is made "
                 "out to is 'bill to'). Say that there is none only when a search in the right place finds none, and say then where you looked.")
    return Empty(result, note)


# -------------------------------------------------------------------------------------------------- figures that nothing shows
# Whether an answer's figures stand on what was looked up. A model that has read the first page of a list adds up what it sees there and gives the sum as the total: such a number is in no RESULT, and the values it was made of are not named either, so nobody can follow it. This finds those numbers by arithmetic alone: a figure that a RESULT shows, or that follows from a few values the answer itself names, is left in peace; the rest is asked for once more, calculated by code over the whole set. It says nothing of whether a figure is right, only that nothing shows it.
_FIGURE = re.compile(r"(?<![\w.#@\[/:-])([$€£₹]\s?)?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w\]/]|[:.,-]\d)(\s?%)?")
_ANY = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
SMALL = 100             # a count this small is read off a list by eye, and the list stands in the answer
MOST_VALUES = 60


def _value(s: str) -> float:
    return float(s.replace(",", ""))


def _near(a: float, b: float, places: int) -> bool:
    return abs(a - b) <= max(0.5 * 10 ** -places, 1e-9) + 1e-9


def explained(v: float, places: int, have: list[float]) -> bool:
    """Whether a figure follows from the values beside it: a sum or a difference of two or three, a product, a share or a quotient of two, or the sum of a run of them."""
    for a, b in combinations(have, 2):
        if _near(a + b, v, places) or _near(abs(a - b), v, places) or _near(a * b, v, places):
            return True
        if b and _near(a / b, v, places) or a and _near(b / a, v, places) or _near(a * b / 100, v, places):
            return True
    for a, b, c in combinations(have[:40], 3):
        if any(_near(x, v, places) for x in (a + b + c, a + b - c, a - b + c, b + c - a, a - b - c, b - a - c, c - a - b, a * b + c)):
            return True
    for i in range(len(have)):
        total = have[i]
        for j in range(i + 1, len(have)):
            total += have[j]
            if _near(total, v, places):
                return True
    return False


def unshown_figures(answer: str, shown: list[str]) -> list[str]:
    """The amounts and large counts of an answer that no RESULT holds and that do not follow from the values it names."""
    text = re.sub(r"```.*?```|\[[^\]\n]*\]\([^)\n]*\)|https?://\S+", " ", answer or "", flags=re.S)
    held = {_value(m.group(0)) for t in shown for m in _ANY.finditer(str(t or ""))}
    found = [(m.group(0).strip(), _value(m.group(2)), len(m.group(2).partition(".")[2]), bool(m.group(1)), bool(m.group(3))) for m in _FIGURE.finditer(text)]
    known = [v for _w, v, _p, _money, share in found if v in held and not share][:MOST_VALUES]       # a value named twice may be two of a sum
    out = []
    for written, v, places, money, share in found:
        if share or v in held or v < SMALL and not money or not money and "," not in written and "." not in written and 1900 <= v <= 2100:
            continue
        if not explained(v, places, known) and not any(_near(x, v, places) for x in held if x > SMALL):
            out.append(written)
        else:
            known.append(v)             # a step on the way: 2,940 = 4,940 - 2,000, then 5,420 = 2,940 + 2,480
    return list(dict.fromkeys(out))


__all__ = ["Empty", "HEAD", "MIXED", "NO_ROW", "TWO_SETS", "explain", "explained", "is_empty", "label", "refs_of", "refs_read", "unshown_figures"]
