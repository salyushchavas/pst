"""What the AI is told of the tables of PDF files (pdftables.py, kept in the index as doc_*; the views pdf_tables, pdf_records, pdf_fields).

- catalog(): which PDFs hold tables, under which headings, and which labels their fields carry, so the AI knows such records are there.
- find(): beside a search for a person, an order or a number: the documents that hold it, each with its row and with what the document
  says once (number, date, customer). The newest of each kind, and how many more there are.
- notes(): after a query over these views: what of the rows it read is not sure. A table whose rows do not add up to its written
  total, a letter no font names, a heading that was not found, two documents with one number and different amounts, and PDFs that have
  no table to read. Only what the query touches is told, and nothing is put right silently."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import closest, documents, filerows, pdftables
from .pdfpage import UNKNOWN
from .prompts import quoted
from .textutil import fold

MAX_WORDS = 8
MAX_DOCS = 4                # documents shown beside a search, one of each kind
MAX_HELD = 400              # documents that hold the words, before they are too many to name one
MAX_CELL, MAX_LINE = 90, 420
MAX_SHOWN_FIELDS = 9
HELD = 0.6                  # the least share of the search's words a document holds
_NUMBERED = re.compile(r"#|\bno\b\.?|\bnumber\b|\bnum\b|\bid\b", re.I)
_TOTAL = re.compile(r"\b(?:total|amount due|balance due|amount payable|net pay)\b", re.I)
VIEWS = re.compile(r"\bpdf_(?:records|tables|fields|documents)\b", re.I)


@dataclass
class Doc:
    blob: str
    att: int
    item: int
    date: str
    file: str
    page: int
    rows: list[str]                                     # "Hours: 160; Rate: $45.00"
    fields: list[str]
    unsure: str = ""
    more: int = 0                                       # documents of the same kind that hold the words too
    words: set = field(default_factory=set)
    of: int = 1                                         # documents that hold the words in all, of every kind
    versions: str = ""                                  # the other versions of it


def _list(raw: str | None) -> list[str]:
    try:
        got = json.loads(raw or "[]")
    except ValueError:
        return []
    return [" ".join(str(c or "").split()) for c in got] if isinstance(got, list) else []


def _said(header: list[str], cells: list[str]) -> str:
    out = [f"{header[k] if k < len(header) and header[k] else f'Column {k + 1}'}: {c[:MAX_CELL]}" for k, c in enumerate(cells) if c]
    return "; ".join(out)[:MAX_LINE]


def unsure(note: str | None, checked: str | None, *cells: str) -> str:
    """What of a table cannot be relied on, in plain words; "" when nothing is known against it."""
    out = []
    if "not settled" in (checked or ""):
        out.append(str(checked))
    if pdftables.NO_HEADER in (note or ""):
        out.append("no heading was found: what its columns are is not known")
    if pdftables.TWO_IN_ONE in (note or ""):
        out.append("two values stand in one cell")
    if any(UNKNOWN in c for c in cells):
        out.append(f"{UNKNOWN} stands for a letter or digit that could not be read")
    return "; ".join(out)


def catalog(conn: sqlite3.Connection, plain, limit_chars: int = 1100) -> str:
    """The headings most PDF tables have and the labels most PDFs carry, with their counts. plain: makes a name from the data safe."""
    try:
        n_files, n_tables, n_rows = conn.execute("SELECT COUNT(DISTINCT t.blob), COUNT(*), COALESCE(SUM(t.n_rows), 0) FROM ix.doc_tables t "
                                                 "JOIN ix.doc_files d USING(blob) WHERE d.same_as IS NULL").fetchone()
        labels = conn.execute("SELECT min(f.label), COUNT(DISTINCT f.blob) AS n FROM ix.doc_fields f JOIN ix.doc_files d USING(blob) WHERE d.same_as "
                              "IS NULL GROUP BY lower(f.label) ORDER BY n DESC, 1 LIMIT 24").fetchall()
        heads: Counter = Counter()
        for header, n in conn.execute("SELECT t.header, COUNT(DISTINCT t.blob) FROM ix.doc_tables t JOIN ix.doc_files d USING(blob) WHERE d.same_as "
                                      "IS NULL AND t.checked IS NOT NULL GROUP BY t.header"):
            heads[", ".join(h for h in _list(header) if h and not re.fullmatch(r"Column \d+", h))] += n
    except sqlite3.Error:
        return ""
    if not n_tables and not labels:
        return ""
    kinds = documents.kinds(conn)
    lines = [f"- {n_files:,} PDF files hold {n_tables:,} tables with {n_rows:,} rows (pdf_records)"]
    if kinds:
        lines.append("- documents (pdf_documents: number, own date, total, who it is from and to), " + "; ".join(kinds))
    if heads:
        lines.append("- headings, with how many files: " + "; ".join(f"{plain(h, 110)} ({n:,})" for h, n in heads.most_common(5)))
    if labels:
        lines.append("- labels of pdf_fields, with how many files: " + ", ".join(f"{plain(a, 30)} ({n:,})" for a, n in labels))
    return "\n".join(lines)[:limit_chars]


def find(conn: sqlite3.Connection, words: list[str], limit: int = MAX_DOCS) -> list[Doc]:
    """The PDFs whose tables or fields hold these words, the newest of each kind."""
    words = [w for w in dict.fromkeys(fold(w) for w in words) if len(w) > 1][:MAX_WORDS]
    if not words:
        return []
    by: dict[str, set[str]] = defaultdict(set)
    held_r, held_f = closest.holds(conn, "r.cells"), closest.holds(conn, "f.value")
    count: dict[str, int] = {}
    for w in words:
        args = closest.holds_args(w)
        blobs = {r[0] for r in conn.execute(f"SELECT DISTINCT r.blob FROM ix.doc_rows r WHERE {held_r} UNION SELECT DISTINCT f.blob FROM ix.doc_fields f "
                                            f"WHERE {held_f} UNION SELECT x.blob FROM ix.att_text x JOIN ix.doc_files d ON d.blob = x.blob "
                                            f"WHERE {closest.holds(conn, 'x.filename')}", [*args, *args, *args])}
        count[w] = len(blobs)
        for b in blobs:
            by[b].add(w)
    known = [w for w in words if count[w]]
    if not known:
        return []
    rare = set(sorted(known, key=lambda w: count[w])[:2])
    kept = {b: ws for b, ws in by.items() if len(ws) >= HELD * len(words) and rare <= ws}
    if not kept:
        return []
    of = len(kept)
    if of > MAX_HELD:                   # too many to look at each: the newest few, and how many there are is said
        newest = conn.execute("SELECT blob FROM ix.doc_files WHERE blob IN (SELECT value FROM json_each(?)) ORDER BY first_at DESC LIMIT ?", (json.dumps(sorted(kept)), MAX_HELD))
        kept = {b: kept[b] for (b,) in newest}
    out: dict[tuple, Doc] = {}
    seen: Counter = Counter()
    for a in conn.execute("SELECT a.blob, a.id, a.item_id, a.filename, i.date FROM attachments a JOIN items i ON i.id = a.item_id JOIN ix.doc_files d "
                          "ON d.blob = a.blob WHERE a.inline = 0 AND d.same_as IS NULL AND a.blob IN (SELECT value FROM json_each(?)) "
                          "ORDER BY i.date DESC, a.id DESC", (json.dumps(sorted(kept)),)).fetchall():
        blob = a["blob"]
        if blob not in kept:
            continue
        doc = _doc(conn, a, words, kept.pop(blob))
        if doc is None:
            continue
        kind = tuple(sorted({s.split(":")[0].casefold() for r in doc.rows[:1] for s in r.split("; ")})) or tuple(
            sorted(s.split(":")[0].casefold() for s in doc.fields))[:4]
        seen[kind] += 1
        if kind not in out and len(out) < limit:
            out[kind] = doc
    for kind, doc in out.items():
        doc.more, doc.of = seen[kind] - 1, of
        doc.versions = documents.others(conn, doc.blob)
    return list(out.values())


def _doc(conn: sqlite3.Connection, a: sqlite3.Row, words: list[str], held: set[str]) -> Doc | None:
    """One document: its rows that hold the words (else the records of the page that does), and its own fields."""
    blob = a["blob"]
    rows = [(r[0], _list(r[1]), _list(r[2]), r[3], r[4]) for r in conn.execute(
        "SELECT r.tab, t.header, r.cells, t.note, t.checked FROM ix.doc_rows r JOIN ix.doc_tables t USING(blob, tab, seg) WHERE r.blob = ? AND "
        "r.role = 'data' ORDER BY r.tab, r.seg, r.row_no LIMIT 3000", (blob,))]
    fields = conn.execute("SELECT tab, label, value FROM ix.doc_fields WHERE blob = ? ORDER BY tab, n LIMIT 2000", (blob,)).fetchall()

    def holds(text: str) -> int:
        text = fold(text)
        return sum(re.search(r"(?<![^\W_])" + re.escape(w), text) is not None or len(w) >= 6 and w in text for w in words)
    best = max((holds(" ".join(c)) for _t, _h, c, *_ in rows), default=0)
    named = max(((holds(str(v)), -t) for t, _l, v in fields), default=(0, 0))
    if best and best >= named[0]:
        hit = [r for r in rows if holds(" ".join(r[2])) == best]
    elif named[0]:
        hit = [r for r in rows if r[0] == -named[1]]
    else:                                                   # only its file name holds them
        hit = [r for r in rows if r[0] == 0]
    page = hit[0][0] if hit else -named[1]
    first = [(l, " ".join(str(v).split())[:MAX_CELL]) for t, l, v in fields if t == page]
    first.sort(key=lambda f: (holds(f[1]) == 0, not (_NUMBERED.search(f[0]) or _TOTAL.search(f[0]) or re.search(r"\bdate|\bperiod|\bto\b", f[0], re.I))))
    if not hit and not first:
        return None
    return Doc(blob, int(a["id"]), int(a["item_id"]), str(a["date"] or ""), str(a["filename"] or ""), page + 1, [_said(h, c) for _t, h, c, *_ in hit[:3]],
               [f"{l}: {v}" for l, v in first[:MAX_SHOWN_FIELDS]], unsure(hit[0][3], hit[0][4], *hit[0][2]) if hit else "", words=held)


def shown(found: list[Doc], mask) -> str:
    """The documents as lines for the AI."""
    lines = []
    for d in found:
        parts = [f"- {mask(d.file)[:90]} (@{d.att}, page {d.page}, in #{d.item}, {d.date[:10]})"]
        parts += [f"  row: {mask(r)}" for r in d.rows]
        if d.fields:
            parts.append(f"  the document: {mask('; '.join(d.fields))}")
        if d.versions:
            parts.append(f"  another version of it: {mask(d.versions)}")
        if d.unsure:
            parts.append(f"  NOT SURE: {mask(d.unsure)}")
        if d.more:
            parts.append(f"  ({d.more:,} more document{'s' if d.more > 1 else ''} of this kind hold{'' if d.more > 1 else 's'} it too: sql over pdf_records lists them)")
        lines.append("\n".join(parts))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------- notes on a query

def _touched(conn: sqlite3.Connection, query: str) -> set[tuple[str, int, int]] | None:
    """(file, page, table) of the rows a query over pdf_records reads; None when it is written in a way that cannot be told."""
    flat = filerows.top_level(query)
    m = re.match(r"\s*select\b.*?\bfrom\b(?P<rest>.*?)(?=\b(?:group\s+by|having|order\s+by|limit|window)\b|;|\Z)", flat, re.I | re.S)
    if not m or filerows._SET.search(flat):
        return None
    rest = query[m.start("rest"):m.end("rest")]
    v = re.search(r"\bpdf_records\b(?:\s+(?:as\s+)?(?!(?:where|join|left|inner|cross|on|group|order|limit|natural|using)\b)([a-z_]\w*))?", rest, re.I)
    if v is None:
        return None
    alias = v.group(1) or "pdf_records"
    try:
        return {tuple(r) for r in conn.execute(f"SELECT DISTINCT {alias}.file_id, {alias}.page, {alias}.table_id FROM {rest} LIMIT 20000")}
    except sqlite3.Error:
        return None


def notes(conn: sqlite3.Connection, query: str) -> str:
    """What the AI must know of the PDF rows its query read. "" when the query reads none, or nothing speaks against them."""
    if not VIEWS.search(query):
        return ""
    try:
        touched = _touched(conn, query) if re.search(r"\bpdf_records\b", query, re.I) else None
        out = [x for x in (_doubtful(conn, touched) if touched is not None or re.search(r"\bpdf_records\b", query, re.I) else "",
                           _versions(conn, query, touched), _without_table(conn)) if x]
    except sqlite3.Error:
        return ""
    return " ".join(out)


def _names(names: list[str], most: int = 4) -> str:
    names = [quoted(n, 70) for n in dict.fromkeys(names)]
    return ", ".join(names[:most]) + (f" and {len(names) - most:,} more" if len(names) > most else "")


def _doubtful(conn: sqlite3.Connection, touched: set | None) -> str:
    """Tables read whose sums do not agree, whose heading was not found, or with a letter that could not be read."""
    odd: dict[str, list[str]] = defaultdict(list)
    for b, tab, seg, note, checked, file in conn.execute(
            "SELECT t.blob, t.tab, t.seg, t.note, t.checked, x.filename FROM ix.doc_tables t JOIN ix.doc_files d USING(blob) LEFT JOIN ix.att_text x "
            "ON x.blob = t.blob WHERE d.same_as IS NULL AND (t.checked LIKE '%not settled%' OR t.note LIKE ? OR t.note LIKE ? OR EXISTS (SELECT 1 FROM "
            "ix.doc_rows r WHERE r.blob = t.blob AND r.tab = t.tab AND r.seg = t.seg AND instr(r.cells, ?) > 0))",
            (f"%{pdftables.NO_HEADER}%", f"%{pdftables.TWO_IN_ONE}%", UNKNOWN)):
        if touched is not None and (b, tab + 1, seg) not in touched:
            continue
        name = str(file or "")
        if "not settled" in (checked or ""):
            odd["rows that do not add up to the total written under them"].append(name)
        elif pdftables.NO_HEADER in (note or "") or pdftables.TWO_IN_ONE in (note or ""):
            odd["columns that could not be told apart for sure"].append(name)
        else:
            odd[f"a letter or digit that could not be read ({UNKNOWN})"].append(name)
    if not odd:
        return ""
    return ("Of the PDF tables " + ("this query read, " if touched is not None else "there are, ") + "; ".join(
        f"{len(set(v)):,} file{'' if len(set(v)) == 1 else 's'} hold{'s' if len(set(v)) == 1 else ''} {k} ({_names(v)})" for k, v in odd.items())
        + ": open those (read_file) before you rely on them, and tell the user which figures are not sure.")


def _versions(conn: sqlite3.Connection, query: str, touched: set | None) -> str:
    """Documents of the rows read that are there in several versions, or bear a date of another month than their email."""
    if not documents.has(conn):
        return _revised(conn, {b for b, *_ in touched} if touched is not None else None)
    return documents.told(conn, {b for b, *_ in touched} if touched is not None else _files(conn, query))


def _files(conn: sqlite3.Connection, query: str) -> set[str]:
    """The PDFs whose documents or fields a query reads; an empty set when it is written in a way that cannot be told."""
    flat = filerows.top_level(query)
    m = re.match(r"\s*select\b.*?\bfrom\b(?P<rest>.*?)(?=\b(?:group\s+by|having|order\s+by|limit|window)\b|;|\Z)", flat, re.I | re.S)
    if not m or filerows._SET.search(flat):
        return set()
    rest = query[m.start("rest"):m.end("rest")]
    v = re.search(r"\b(pdf_documents|pdf_fields)\b(?:\s+(?:as\s+)?(?!(?:where|join|left|inner|cross|on|group|order|limit|natural|using)\b)([a-z_]\w*))?", rest, re.I)
    if v is None:
        return set()
    return {str(r[0]) for r in conn.execute(f"SELECT DISTINCT {v.group(2) or v.group(1)}.file_id FROM {rest} LIMIT 20000")}


def _revised(conn: sqlite3.Connection, blobs: set[str] | None) -> str:
    """Documents with the same number from the same sender with another total: one may replace the other, and both were counted."""
    by: dict[tuple, dict[str, tuple[str, str]]] = defaultdict(dict)
    numbers: dict[str, set] = defaultdict(set)
    totals: dict[str, set] = defaultdict(set)
    for b, label, value in conn.execute("SELECT f.blob, f.label, f.value FROM ix.doc_fields f JOIN ix.doc_files d USING(blob) WHERE d.same_as IS NULL AND f.tab = 0"):
        if blobs is not None and b not in blobs:
            continue
        label, value = str(label), " ".join(str(value).split())
        if _NUMBERED.search(label) and any(c.isdigit() for c in value) and 3 <= len(value) <= 30 and re.search(r"\binv|\bbill|\bquote|\border|\bp\.?o\b", label, re.I):
            numbers[b].add(value.casefold())
        elif _TOTAL.search(label) and (n := pdftables.number(value)) is not None:
            totals[b].add(round(n, 2))
    if len(numbers) < 2:
        return ""
    first = {b: (str(f or ""), " ".join(str(t or "").split())[:40].casefold(), str(d or "")[:10]) for b, f, t, d in conn.execute(
        "SELECT x.blob, x.filename, substr(x.text, 1, 200), d.first_at FROM ix.att_text x JOIN ix.doc_files d ON d.blob = x.blob "
        "WHERE x.blob IN (SELECT value FROM json_each(?))", (json.dumps(sorted(numbers)),))}
    for b, ns in numbers.items():
        for n in ns:
            by[(n, first.get(b, ("", "", ""))[1])][b] = first.get(b, ("", "", ""))
    said = []
    for (n, _who), docs in by.items():
        amounts = [frozenset(totals[b]) for b in docs]
        if len(docs) > 1 and len(set(amounts)) > 1:
            said.append(f"number {n[:30]}: " + ", ".join(f"{_names([f])} of {d}" for f, _w, d in sorted(docs.values(), key=lambda x: x[2])[:3]))
    if not said:
        return ""
    return (f"{len(said):,} document number{'s stand' if len(said) > 1 else ' stands'} on more than one document with different totals ({'; '.join(said[:3])}"
            f"{'; …' if len(said) > 3 else ''}): the later may replace the earlier, and these rows hold both. Look at them, and tell the user which was counted.")


def _without_table(conn: sqlite3.Connection) -> str:
    """How many PDFs have nothing these views can show."""
    total, scans, locked = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(x.status = 'scanned' OR x.note LIKE 'scanned%' OR x.note = 'ocr'), 0), COALESCE(SUM(d.status NOT IN ('ok', 'empty', "
        "'truncated')), 0) FROM ix.doc_files d LEFT JOIN ix.att_text x ON x.blob = d.blob WHERE d.same_as IS NULL").fetchone()
    cut = conn.execute("SELECT COUNT(*) FROM ix.doc_files WHERE status = 'truncated' OR unplaced > 0").fetchone()[0]
    if not scans + locked + cut:
        return ""
    parts = [f"{scans:,} are scanned pictures" if scans else "", f"{locked:,} could not be opened" if locked else "", f"{cut:,} were read in part" if cut else ""]
    return f"Not in these views: of {total:,} PDF files " + ", ".join(p for p in parts if p) + "; a count or total from them leaves those out: say so when it matters."


__all__ = ["Doc", "VIEWS", "catalog", "find", "notes", "shown", "unsure"]
