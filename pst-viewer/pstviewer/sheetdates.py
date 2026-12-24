"""Dates whose day and month the spreadsheet program swapped, put right when a mailbox is prepared.

A date typed the American way (07/04/2025, July 4) on a computer set to day-first dates is taken for 7 April whenever
its day is 12 or less, and stays plain text when it is more (07/14/2025 has no 14th month). The column then holds text
dates that can only be month-first beside date cells whose day is never above 12: half of the start dates of a list are
months off, and nobody sees it, because the same computer shows the cell the way it was typed. The other way round
(day-first dates typed on a month-first computer) leaves the same marks.

Told by the marks alone, never by a column's name: every date cell of the column has a day of 12 or less, every text
date has one part above 12, always the same one, and together that is far too regular for chance. A column that mixes
swapped and right dates (a list pasted together from the others) is put right only where the same record, with the same
date, stands in a column that was told for sure. Every change is kept in ix.sheet_dates with what the file holds."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from datetime import date

_TEXT = re.compile(r"\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{4}|\d{2})\s*")
_CELL = re.compile(r"(\d{4})-(\d\d)-(\d\d)( 00:00(?::00)?)?")
CHANCE_CELL, CHANCE_TEXT = 12 / 30.4, 1 - 12 / 30.4     # a day of 12 or less, and one above, by chance
SURE = 50.0             # how many times likelier the marks are when swapped than by chance
SAME = 2                # identifying cells (no other date stands beside them) two rows share when they are one record


def _name(header: list, k: int) -> str:
    return re.sub(r"[\W_]+", "", str(header[k] or "").casefold()) if k < len(header) else ""


def swapped(iso: str) -> str:
    """"2025-04-07" as "2025-07-04"; "" when that is no date."""
    m = _CELL.fullmatch(iso)
    if not m or int(m.group(3)) > 12:
        return ""
    return f"{m.group(1)}-{m.group(3)}-{m.group(2)}{m.group(4) or ''}"


def _others(cells: list[str], k: int) -> set[str]:
    """The words of a row that tell which record it is: no numbers, no dates."""
    return {c for i, v in enumerate(cells) if i != k and len(c := " ".join(v.casefold().split())) >= 4
            and re.search(r"[^\W\d_]{3}", c)}


def _days(texts: list[tuple[int, int, int]], first: bool) -> list[int]:
    out = []
    for a, b, y in texts:
        try:
            out.append(date(y, a if first else b, b if first else a).toordinal())
        except ValueError:
            pass
    return out


def _span(days: list[int]) -> int:
    return max(days) - min(days) if days else 0


def put_right(conn: sqlite3.Connection, prefix: str = "") -> int:
    """Finds the swapped dates of sheet_rows, writes the right ones there and in the files' text, and each change to
    sheet_dates. The number of dates changed. Run once, before the text index is built."""
    from .sheets import row_hash

    p = prefix
    heads = {(b, t, s): json.loads(h or "[]") for b, t, s, h in conn.execute(
        f"SELECT blob, tab, seg, header FROM {p}sheet_tables WHERE kind = 'table'")}
    cells_of: dict[tuple, list[tuple[int, str]]] = defaultdict(list)    # (blob, tab, seg, column) -> date cells
    texts_of: dict[tuple, list[tuple[int, int, int]]] = defaultdict(list)
    for b, t, s, n, raw in conn.execute(f"SELECT blob, tab, seg, row_no, cells FROM {p}sheet_rows WHERE role = 'data'"):
        if (b, t, s) not in heads or not re.search(r"\d[-/.]\d", raw or ""):
            continue
        for k, v in enumerate(json.loads(raw)):
            v = str(v or "")
            if len(v) > 20 or not v[:1].strip() and not v.strip():
                continue
            if _CELL.fullmatch(v):
                cells_of[(b, t, s, k)].append((n, v))
            elif m := _TEXT.fullmatch(v):
                a, c, y = (int(x) for x in m.groups())
                texts_of[(b, t, s, k)].append((a, c, y + 2000 if y < 70 else y + 1900 if y < 100 else y))

    # columns that bear the marks, their likelihoods pooled over the sheets of one file that name the column alike
    marked: dict[tuple, bool] = {}
    pooled: dict[tuple, float] = defaultdict(lambda: 1.0)
    for key, texts in texts_of.items():
        cells, name = cells_of.get(key), _name(heads[key[:3]], key[3])
        if not cells or not name or any(int(v[8:10]) > 12 for _n, v in cells):
            continue
        month_first = all(b > 12 >= a for a, b, _y in texts)
        if not month_first and not all(a > 12 >= b for a, b, _y in texts):
            continue
        said = _days(texts, month_first)
        was = [date.fromisoformat(v[:10]).toordinal() for _n, v in cells]
        now = [date.fromisoformat(swapped(v)[:10]).toordinal() for _n, v in cells]
        if _span(said + now) > _span(said + was):
            continue                # put right, the dates would lie further apart: not swapped, or not all of them
        marked[key] = month_first
        pooled[(key[0], name, month_first)] *= (1 / CHANCE_CELL) ** len(cells) * (1 / CHANCE_TEXT) ** len(texts)
    sure = {key for key, mf in marked.items() if pooled[(key[0], _name(heads[key[:3]], key[3]), mf)] >= SURE}
    if not sure:
        return 0

    def row(key: tuple, n: int) -> list[str]:
        got = conn.execute(f"SELECT cells FROM {p}sheet_rows WHERE blob = ? AND tab = ? AND seg = ? AND row_no = ?",
                           (*key[:3], n)).fetchone()
        return [str(c or "") for c in json.loads(got[0])] if got else []

    # a cell that stands beside many dates (the company, a status) says nothing of which record a row is
    beside: dict[str, set[str]] = defaultdict(set)
    if len(sure) < len(cells_of):
        for key, cells in cells_of.items():
            for n, v in cells:
                for o in _others(row(key, n), key[3]):
                    beside[o].add(v[:10])

    def record(key: tuple, n: int) -> set[str]:
        return {o for o in _others(row(key, n), key[3]) if len(beside[o]) <= 2}

    change: dict[tuple, dict[int, str]] = defaultdict(dict)     # (blob, tab, seg, row) -> {column: right date}
    known: dict[str, list[set[str]]] = defaultdict(list)        # a date as held -> the records it stands in
    for key in sure:
        for n, v in cells_of[key]:
            if swapped(v) != v:
                change[(*key[:3], n)][key[3]] = swapped(v)
                known[v[:10]].append(record(key, n))
    for key, cells in cells_of.items():         # the same record in a list pasted together from the others
        if key in sure:
            continue
        for n, v in cells:
            if v[:10] in known and swapped(v):
                mine = record(key, n)
                if any(len(same := mine & other) >= SAME or any(len(beside[o]) == 1 for o in same)
                       for other in known[v[:10]]):
                    change[(*key[:3], n)][key[3]] = swapped(v)

    count, lines = 0, defaultdict(list)
    for (b, t, s, n), new in change.items():
        cells = row((b, t, s), n)
        held = {k: cells[k] for k in new}
        others = sorted(_others(cells, -1), key=len, reverse=True)[:3]
        for k, v in new.items():
            conn.execute(f"INSERT OR REPLACE INTO {p}sheet_dates(blob, tab, seg, row_no, col, was, now) "
                         "VALUES(?,?,?,?,?,?,?)", (b, t, s, n, k, held[k], v))
            cells[k] = v
            count += 1
            lines[b].append((others, held[k], v))
        conn.execute(f"UPDATE {p}sheet_rows SET cells = ?, row_hash = ? WHERE blob = ? AND tab = ? AND seg = ? AND "
                     "row_no = ?", (json.dumps(cells, ensure_ascii=False, separators=(",", ":")), row_hash(cells), b, t, s, n))
    for b, todo in lines.items():
        _in_text(conn, p, b, todo)
    return count


def _in_text(conn: sqlite3.Connection, p: str, blob: str, todo: list[tuple[list[str], str, str]]) -> None:
    """The same dates in the file's text (what a search and read_file show): the lines that hold the row's words."""
    got = conn.execute(f"SELECT text FROM {p}att_text WHERE blob = ?", (blob,)).fetchone()
    if not got or not got[0]:
        return
    out = got[0].split("\n")
    low = [" ".join(x.casefold().split()) for x in out]
    done: set[int] = set()
    for others, was, now in todo:
        for i, line in enumerate(low):
            if i not in done and was in out[i] and others and all(o in line for o in others):
                out[i] = out[i].replace(was, now, 1)
                done.add(i)
                break
    conn.execute(f"UPDATE {p}att_text SET text = ? WHERE blob = ?", ("\n".join(out), blob))


class Told:
    """Which of the put-right dates a RESULT shows, for the note that goes with it (said once per question)."""

    def __init__(self, conn: sqlite3.Connection):
        self.rows: list[tuple[str, str, list[str], str]] = []       # (now, was, the row's words, the column's name)
        try:
            got = conn.execute(
                "SELECT d.now, d.was, d.col, r.cells, t.header FROM ix.sheet_dates d JOIN ix.sheet_rows r USING(blob, tab, "
                "seg, row_no) JOIN ix.sheet_tables t USING(blob, tab, seg) LIMIT 20000").fetchall()
        except sqlite3.Error:
            return                  # an index made before the dates were looked at
        seen = set()
        for now, was, col, cells, header in got:
            cells, header = json.loads(cells or "[]"), json.loads(header or "[]")
            words = sorted(_others([str(c or "") for c in cells], col), key=len, reverse=True)[:6]
            key = (now, was, *words)
            if words and key not in seen:
                seen.add(key)
                self.rows.append((now[:10], was[:10], words, str(header[col]) if col < len(header) else ""))

    def note(self, result: str) -> str:
        """The APP NOTE for a result that shows such dates; "" for one that shows none."""
        if not self.rows:
            return ""
        low, n, names = " ".join(result.casefold().split()), 0, []
        for now, _was, words, name in self.rows:
            if now in low and any(w in low for w in words):
                n += 1
                if name and name not in names:
                    names.append(name)
        if not n:
            return ""
        return ("Some dates in this RESULT were put right by the app: Excel had swapped their day and month (typed "
                "07/04/2025 for July 4, held in the file as 2025-04-07). Use the dates as the RESULT gives them, never swap "
                "them again, and say in one short line of the answer that Excel had swapped day and month of some dates and "
                "they are shown put right.")
