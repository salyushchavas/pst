"""Two lists compared by code: who is only in one, who is in both, what changed.

Asked who is new in April's payroll against March's, the AI wrote a query of its own each time: over the names of the sheet tabs
once, over one shared table that keeps a repeated row only once another time. Which file is which is the AI's to say; what is in
one and not in the other is not."""
from __future__ import annotations

import difflib
import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from . import rowfind, values
from .mask import column_token, mask_value

MAX_ROWS = 100_000
MAX_NAMED = 60          # names written out of one list; the saved result holds them all
MAX_CHANGED = 12        # columns whose values changed that are told
CHANGES_SHOWN = 6       # changes written out of one column
_REF = re.compile(r"\s*(?:file|attachment)?\s*[@#]?\s*(\d{1,12})\s*(?:[/|:,]?\s*(?:sheet|tab)?\s*[:=]?\s*(.+?))?\s*", re.I)


class CannotCompare(ValueError):
    """Told to the AI as it stands."""


@dataclass
class Side:
    name: str                                   # as told: "@12 March.xlsx"
    rows: list[tuple[dict, str]] = field(default_factory=list)      # ({column key: value}, its source)
    columns: dict[str, str] = field(default_factory=dict)           # column key -> as the file writes it
    item: int = 0
    held: dict[str, list[int]] = field(default_factory=dict)        # the key of each one -> its rows


def _key(name) -> str:
    return re.sub(r"[\W_]+", "", str(name or "").casefold())


def side_of_file(conn: sqlite3.Connection, ref: str) -> Side | None:
    """The data rows of a spreadsheet: "@12", "@12 / March" (one sheet of it), or its file name (the newest that has it). None
    when it names no attachment."""
    m = _REF.fullmatch(str(ref or ""))
    tab = ""
    cols = "SELECT a.id, a.item_id, a.filename, a.blob FROM attachments a "
    if m:
        a, tab = conn.execute(cols + "WHERE a.id = ?", (int(m.group(1)),)).fetchone(), (m.group(2) or "").strip(" '\"")
    else:
        a = conn.execute(cols + "JOIN items i ON i.id = a.item_id WHERE lower(a.filename) = lower(?) ORDER BY i.date DESC, a.id DESC",
                         (str(ref or "").strip(),)).fetchone()
    if a is None:
        return None
    tabs = {r[0]: str(r[1] or "") for r in conn.execute("SELECT tab, name FROM ix.sheet_tabs WHERE blob = ?", (a[3],))}
    want = None
    if tab:
        want = [t for t, n in tabs.items() if _key(n) == _key(tab)] or [t for t, n in tabs.items() if _key(tab) in _key(n)]
        if not want:
            raise CannotCompare(f"@{a[0]} {a[2]} has no sheet {tab!r}. Its sheets: {', '.join(tabs.values())[:600]}")
    side = Side(f"@{a[0]} {a[2]}" + (f", sheet {', '.join(tabs[t] for t in want)}" if want else ""), item=int(a[1]))
    for r in conn.execute("SELECT r.tab, r.cells, t.header FROM ix.sheet_rows r JOIN ix.sheet_tables t ON t.blob = r.blob AND "
                          "t.tab = r.tab AND t.seg = r.seg WHERE r.blob = ? AND r.role = 'data' ORDER BY r.tab, r.row_no LIMIT ?",
                          (a[3], MAX_ROWS)):
        if want is None or r[0] in want:
            _add(side, json.loads(r[2] or "[]"), json.loads(r[1] or "[]"), f"e:{a[1]}")
    if not side.rows:
        raise CannotCompare(f"{side.name} holds no rows of a table the app could read" + (
            "" if tabs else " (it is no spreadsheet: read both files and compare what they say)") + ".")
    return side


def _add(side: Side, header: list, cells: list, src: str) -> None:
    got = {}
    for name, v in zip(header, cells):
        k, v = _key(name), " ".join(str(v if v is not None else "").split())
        if k and v and k not in got:
            got[k] = v
            side.columns.setdefault(k, " ".join(str(name).split()))
    if got:
        side.rows.append((got, src))


def side_of_result(name: str, columns: list[str], rows) -> Side:
    """A saved result's rows: (cells, source) each."""
    side = Side(name)
    for cells, src in rows:
        if len(side.rows) >= MAX_ROWS:
            break
        _add(side, columns, list(cells), src)
    return side


def _names_things(side: Side, k: str) -> float:
    """How well a column names each row of a list: words, not numbers, codes or dates, nearly as many different ones as rows."""
    vals = [r[k] for r, _ in side.rows if r.get(k)]
    if not vals or k in rowfind._COUNTER:
        return 0.0
    words = sum(1 for v in vals if re.search(r"[^\W\d_]{2}", v) and not re.search(r"\d", v) and len(v) <= 80) / len(vals)
    return words * len({_one(v) for v in vals}) / len(side.rows) if words > 0.8 else 0.0


def column(left: Side, right: Side, by: str) -> str:
    """The column that names each one in both lists: the one asked for, else the only one that can be meant. Never a guess between
    two: a payroll by "Name On Account" has one new name, by "Consultant Name" none."""
    both = [k for k in left.columns if k in right.columns]
    if not both:
        raise CannotCompare(f"No column stands in both. {left.name} has: {', '.join(left.columns.values())[:500]}. {right.name} has: "
                            f"{', '.join(right.columns.values())[:500]}")
    names = lambda ks: ", ".join(repr(left.columns[k]) for k in ks)[:700]  # noqa: E731
    want = _key(by)
    if want in both:
        return want
    if want:
        near = [k for k in both if want in k or k in want] or difflib.get_close_matches(want, both, 3, 0.75)
        if len(near) == 1:
            return near[0]
        raise CannotCompare(f"{by!r} may be more than one column: give by as the one the question means, of {names(near)}." if near else
                            f"There is no column {by!r} in both. Give by as one of {names(both)}.")
    score = {k: min(_names_things(left, k), _names_things(right, k)) for k in both}
    best = max(score.values())
    near = [k for k in both if score[k] and score[k] >= 0.6 * best]
    if len(near) != 1:
        raise CannotCompare("Give by: the column that names each one the question is about, " +
                            (f"such as {names(near)}." if near else f"one of {names(both)}."))
    return near[0]


def _one(v: str) -> str:
    """The same for one name written two ways ("Ravi Kumar", "KUMAR, RAVI")."""
    return values.name_key(v) or _key(v) or v


@dataclass
class Compared:
    by: str
    left: Side
    right: Side
    only_left: list[str]
    only_right: list[str]
    both: list[str]
    alike: list[tuple[str, str]]                        # one in each list alone, written nearly the same
    changed: dict[str, list[tuple[str, str, str]]]      # column -> (who, before, now)
    shown: dict[str, str]                               # key -> as written


def compare(left: Side, right: Side, by: str = "") -> Compared:
    k = column(left, right, by)
    shown: dict[str, str] = {}
    for side in (left, right):
        side.held = {}
        for n, (row, _src) in enumerate(side.rows):
            if row.get(k):
                one = _one(row[k])
                shown.setdefault(one, row[k])
                side.held.setdefault(one, []).append(n)
    only_left = [x for x in left.held if x not in right.held]
    only_right = [x for x in right.held if x not in left.held]
    alike = [(a, b) for a in only_left[:400] for b in only_right[:400] if not re.search(r"\d", shown[a] + shown[b])
             and difflib.SequenceMatcher(None, shown[a].casefold(), shown[b].casefold()).ratio() > 0.85]
    changed: dict[str, list] = {}
    both = [x for x in left.held if x in right.held]
    for c in left.columns:
        if c == k or c not in right.columns or c in rowfind._COUNTER:
            continue
        for x in both:
            a, b = ([v for v in dict.fromkeys(s.rows[n][0].get(c, "") for n in s.held[x]) if v] for s in (left, right))
            if {_same(v) for v in a} != {_same(v) for v in b}:
                changed.setdefault(c, []).append((x, " / ".join(a), " / ".join(b)))
    return Compared(k, left, right, only_left, only_right, both, alike, changed, shown)


def _same(v: str) -> str:
    n = values.to_number(v) if re.fullmatch(r"[\s$€£₹\d.,()-]+", v) else None
    return str(float(n)) if n is not None else str(values.to_date(v) or "") or _key(v)


def told(c: Compared, mask: Callable[[str], str]) -> str:
    """The whole comparison in words: the lists as they are, "none" when one is empty."""
    def cell(col: str, v: str) -> str:
        return mask(str(mask_value(column_token(c.left.columns.get(col, "")), v)))[:80] or "(blank)"

    def named(keys: list[str]) -> str:
        if not keys:
            return "none"
        return f"{len(keys):,}: " + "; ".join(cell(c.by, c.shown[x]) for x in keys[:MAX_NAMED]) + (
            f"; … and {len(keys) - MAX_NAMED:,} more (the saved result has them all)" if len(keys) > MAX_NAMED else "")

    l, r = mask(c.left.name), mask(c.right.name)
    others = [mask(n) for k, n in c.left.columns.items() if k in c.right.columns and k != c.by and k not in rowfind._COUNTER]
    out = [f"Compared by the column {mask(c.left.columns[c.by])!r}, each one counted once however it is written" + (
        f" (give by for another: {', '.join(others)[:300]})" if others else "") + ":",
           f"- {l}: {len(c.left.held):,} different in {len(c.left.rows):,} rows" + (f" (in #{c.left.item})" if c.left.item else ""),
           f"- {r}: {len(c.right.held):,} different in {len(c.right.rows):,} rows" + (f" (in #{c.right.item})" if c.right.item else ""),
           f"Only in {l}: {named(c.only_left)}", f"Only in {r}: {named(c.only_right)}", f"In both: {len(c.both):,}"]
    if c.alike:
        out.append("Perhaps one and the same, written differently: " + "; ".join(
            f"{cell(c.by, c.shown[a])} / {cell(c.by, c.shown[b])}" for a, b in c.alike[:10]))
    if c.changed:
        out.append("What changed for those in both (left -> right):")
        few = sorted(c.changed.items(), key=lambda x: len(x[1]))
        for col, rows in few[:MAX_CHANGED]:
            out.append(f"- {mask(c.left.columns[col])}: {len(rows):,} of {len(c.both):,}" + (" (" + "; ".join(
                f"{cell(c.by, c.shown[x])}: {cell(col, a)} -> {cell(col, b)}" for x, a, b in rows[:CHANGES_SHOWN]) + (
                    "; …" if len(rows) > CHANGES_SHOWN else "") + ")" if len(rows) <= max(CHANGES_SHOWN, len(c.both) // 3) else ""))
        if len(few) > MAX_CHANGED:
            out.append(f"- and {len(few) - MAX_CHANGED} more columns")
    elif c.both:
        out.append("Nothing else changed for those in both.")
    return "\n".join(out)


def rows(c: Compared) -> tuple[list[str], list[tuple[list, list[str]]]]:
    """The comparison as a table: each one with where it stands, and its sources."""
    out = []
    for keys, where in ((c.only_left, f"only in {c.left.name}"), (c.only_right, f"only in {c.right.name}"), (c.both, "in both")):
        for x in keys:
            src = list(dict.fromkeys(s.rows[n][1] for s in (c.left, c.right) for n in s.held.get(x, []) if s.rows[n][1]))
            out.append(([c.shown[x], where], src))
    return [c.left.columns[c.by], "Where"], out
