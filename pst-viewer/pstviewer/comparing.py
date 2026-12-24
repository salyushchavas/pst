"""Two lists compared by code: who is only in one, who is in both, what changed.

Asked who is new in April's payroll against March's, the AI wrote a query of its own each time: over the names of the sheet tabs
once, over one shared table that keeps a repeated row only once another time. Which file is which is the AI's to say; what is in
one and not in the other is not.

Every row of both lists is read, whatever their size: "nobody new" is said of the whole lists or not at all. Values are compared by
values.compare: a currency, a unit, a leading zero and every digit count. What the comparison took for one (two spellings) and what
it could not tell apart (two people of one name) is said, never decided in silence."""
from __future__ import annotations

import difflib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Iterable, Iterator

from . import rowfind, textutil, values
from .mask import column_token, mask_value

IN_MEMORY = 100_000     # rows of both lists held at once; longer lists are compared part by part through a file on disk
SAMPLE = 5_000          # rows read to see which column names each one
MAX_NAMED = 60          # names written out of one list; the saved result holds them all
MAX_CHANGED = 12        # columns whose values changed that are told
CHANGES_SHOWN = 6       # changes written out of one column
MAX_PAIRS = 250_000     # rows of one name in one list times those in the other: more are not paired row by row, and that is said
MAX_ALIKE = 400         # names of each list held against each other for a slip of the pen
_REF = re.compile(r"\s*(?:file|attachment)?\s*[@#]?\s*(\d{1,12})\s*(?:[/|:,]?\s*(?:sheet|tab)?\s*[:=]?\s*(.+?))?\s*", re.I)


class CannotCompare(ValueError):
    """Told to the AI as it stands."""


Rows = Iterable[tuple[list, str]]


@dataclass
class Side:
    """One list. columns: column key -> as the list writes it (a blank column too); read: its rows from the first, each time it is
    called: ({column key: value}, its source)."""
    name: str
    columns: dict[str, str]
    read: Callable[[], Iterator[tuple[dict, str]]]
    item: int = 0


def _key(name) -> str:
    return re.sub(r"[\W_]+", "", str(name or "").casefold())


def _plain(v) -> str:
    return " ".join(str(v if v is not None else "").split())


def _heads(header: list) -> list[str]:
    """A key for each column; a name that stands twice keeps both ("rate", "rate2")."""
    out: list[str] = []
    for h in header:
        k, n = _key(h), 1
        while k and (k if n == 1 else f"{k}{n}") in out:
            n += 1
        out.append(k if n == 1 or not k else f"{k}{n}")
    return out


def _shown_columns(headers: Iterable[list]) -> dict[str, str]:
    out: dict[str, str] = {}
    for header in headers:
        for k, h in zip(_heads(header), header):
            if k:
                name = _plain(h)
                out.setdefault(k, name if k == _key(name) else f"{name} ({k[len(_key(name)):]})")
    return out


def side_of_file(conn: sqlite3.Connection, ref: str) -> Side | None:
    """The data rows of a spreadsheet: "@12", "@12 / March" (one sheet of it), or its file name (the newest that has it), also with
    a sheet. None when it names no attachment."""
    text = str(ref or "").strip()
    m = _REF.fullmatch(text)
    tab = ""
    cols = "SELECT a.id, a.item_id, a.filename, a.blob FROM attachments a "

    def named(name: str):
        return conn.execute(cols + "JOIN items i ON i.id = a.item_id WHERE lower(a.filename) = lower(?) ORDER BY i.date DESC, a.id DESC",
                            (name.strip(),)).fetchone()
    if m:
        a, tab = conn.execute(cols + "WHERE a.id = ?", (int(m.group(1)),)).fetchone(), (m.group(2) or "").strip(" '\"")
    else:
        a = named(text)
        if a is None and "/" in text:
            name, _, tab = text.rpartition("/")
            a, tab = named(name), re.sub(r"^\s*(?:sheet|tab)\s*[:=]?\s+", "", tab, flags=re.I).strip(" '\"")
    if a is None:
        return None
    tabs = {r[0]: str(r[1] or "") for r in conn.execute("SELECT tab, name FROM ix.sheet_tabs WHERE blob = ? ORDER BY tab", (a[3],))}
    want = list(tabs)
    if tab:
        want = [t for t, n in tabs.items() if _key(n) == _key(tab)] or [t for t, n in tabs.items() if _key(tab) in _key(n)]
        if not want:
            raise CannotCompare(f"@{a[0]} {a[2]} has no sheet {tab!r}. Its sheets: {', '.join(tabs.values())[:600]}")
    name = f"@{a[0]} {a[2]}" + (f", sheet {', '.join(tabs[t] for t in want)}" if tab else "")
    chosen = ", ".join("?" * len(want)) or "NULL"
    heads = {(r[0], r[1]): json.loads(r[2] or "[]") for r in conn.execute(
        f"SELECT tab, seg, header FROM ix.sheet_tables WHERE blob = ? AND tab IN ({chosen}) ORDER BY tab, seg", (a[3], *want))}
    keys = {at: _heads(h) for at, h in heads.items()}

    def read() -> Iterator[tuple[dict, str]]:
        for r in conn.cursor().execute(f"SELECT tab, seg, cells FROM ix.sheet_rows WHERE blob = ? AND tab IN ({chosen}) AND role = 'data' "
                                       "ORDER BY tab, row_no", (a[3], *want)):
            got = _row(keys.get((r[0], r[1]), []), json.loads(r[2] or "[]"))
            if got:
                yield got, f"e:{a[1]}"
    if next(read(), None) is None:
        raise CannotCompare(f"{name} holds no rows of a table the app could read" + (
            "" if tabs else " (it is no spreadsheet: read both files and compare what they say)") + ".")
    return Side(name, _shown_columns(heads.values()), read, int(a[1]))


def _row(keys: list[str], cells: list) -> dict:
    return {k: v for k, v in ((k, _plain(c)) for k, c in zip(keys, cells) if k) if v}


def side_of_result(name: str, columns: list[str], rows: Rows | Callable[[], Rows]) -> Side:
    """A saved result's rows: (cells, source) each, or what gives them from the first each time it is called."""
    keys = _heads(columns)
    if not callable(rows):
        kept = [(_row(keys, list(cells)), src) for cells, src in rows]
        return Side(name, _shown_columns([columns]), lambda: iter(kept))
    return Side(name, _shown_columns([columns]), lambda: ((_row(keys, list(cells)), src) for cells, src in rows()))


# ---------------------------------------------------------------------------------------------- which column names each one
def _names_things(sample: list[dict], k: str) -> float:
    """How well a column names each row of a list: words, not numbers, codes or dates, nearly as many different ones as rows."""
    vals = [r[k] for r in sample if r.get(k)]
    if not vals or k in rowfind._COUNTER:
        return 0.0
    words = sum(1 for v in vals if re.search(r"[^\W\d_]{2}", v) and not re.search(r"\d", v) and len(v) <= 80) / len(vals)
    return words * len({_one(v) for v in vals}) / len(sample) if words > 0.8 else 0.0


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
    samples = [[r for (r, _src), _n in zip(side.read(), range(SAMPLE))] for side in (left, right)]
    score = {k: min(_names_things(s, k) for s in samples) for k in both}
    best = max(score.values())
    near = [k for k in both if score[k] and score[k] >= 0.6 * best]
    if len(near) != 1:
        raise CannotCompare("Give by: the column that names each one the question is about, " +
                            (f"such as {names(near)}." if near else f"one of {names(both)}."))
    return near[0]


# ---------------------------------------------------------------------------------------------- who is who
def _one(v: str) -> str:
    """The same for one name written two ways ("Ravi Kumar", "KUMAR, RAVI"); a number or code as it is written: 00123 is not 123."""
    if re.search(r"\d", v):
        return " ".join(unicodedata.normalize("NFKC", v).casefold().split())
    return values.name_key(v) or _key(v) or v.casefold()


def _initials(v: str) -> str:
    """The single letters of a name that its key leaves out ("Ravi K. Kumar": k)."""
    if re.search(r"\d", v):
        return ""
    words, kept = re.findall(r"[^\W_]+", v.casefold()), set(textutil.name_tokens(v))
    return "".join(sorted(w for w in words if len(w) == 1 and w not in kept))


def _who(written: Iterable[str]) -> dict[str, str]:
    """Each name as written -> the one it stands for. "Ravi K. Nair" and "Ravi S. Nair" are two, and "Ravi Nair" beside them a third."""
    base = {v: (_one(v), _initials(v)) for v in written}
    apart: dict[str, set] = {}
    for one, letters in base.values():
        if letters:
            apart.setdefault(one, set()).add(letters)
    return {v: f"{one}|{letters}" if len(apart.get(one, ())) > 1 else one for v, (one, letters) in base.items()}


@dataclass
class Held:
    """What a list holds, by the one each row is about."""
    rows: int = 0                                                   # all its rows
    blank: int = 0                                                  # rows with nothing in the column that names them
    of: dict[str, int] = field(default_factory=dict)                # one -> how many rows, in the list's order
    src: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class Compared:
    by: str
    left: Side
    right: Side
    held: tuple[Held, Held]
    only_left: list[str]
    only_right: list[str]
    both: list[str]
    alike: list[tuple[str, str]]                        # one in each list alone, written nearly the same
    alike_all: bool                                     # every name was held against every other for that
    joined: list[list[str]]                             # spellings taken as one
    changed: dict[str, int]                             # column -> how many of those in both
    examples: dict[str, list[tuple[str, str, str]]]     # column -> the first ones (who, before, now)
    blanked: dict[str, tuple[int, int]]                 # column -> (blank now, blank before)
    form: dict[str, list]                               # column -> [how many, (who, before, now)]: one value written another way
    counts: list[tuple[str, int, int]]                  # in both, on another number of rows
    doubted: list[tuple[int, str, str, list[str]]]      # (side, who, column, values): one name, perhaps two people
    said: dict[str, list[str]]                          # one -> what changed, in words
    shown: dict[str, str]                               # one -> as written
    unpaired: int = 0                                   # ones on so many rows that only their values were compared, not row by row


def compare(left: Side, right: Side, by: str = "") -> Compared:
    k = column(left, right, by)
    sides = (left, right)
    written: list[dict[str, list]] = [{}, {}]           # as written -> [rows, sources]
    held = (Held(), Held())
    for side, got, h in zip(sides, written, held):
        for row, src in side.read():
            h.rows += 1
            v = row.get(k)
            if not v:
                h.blank += 1
                continue
            at = got.setdefault(v, [0, []])
            at[0] += 1
            if src and src not in at[1] and len(at[1]) < 50:
                at[1].append(src)
    who = _who([*written[0], *written[1]])
    shown: dict[str, str] = {}
    spelt: dict[str, list[str]] = {}
    for got, h in zip(written, held):
        for v, (n, src) in got.items():
            one = who[v]
            shown.setdefault(one, v)
            h.of[one] = h.of.get(one, 0) + n
            have = h.src.setdefault(one, [])
            have.extend(s for s in src if s not in have)
            if all(values.compare(v, w) != "same" for w in spelt.setdefault(one, [])):
                spelt[one].append(v)
    a, b = held[0].of, held[1].of
    only_left, only_right = [x for x in a if x not in b], [x for x in b if x not in a]
    alike, whole = _alike(only_left, only_right, shown)
    c = Compared(k, left, right, held, only_left, only_right, [x for x in a if x in b], alike, whole,
                 [v for v in spelt.values() if len(v) > 1], {}, {}, {}, {}, [(x, a[x], b[x]) for x in a if x in b and a[x] != b[x]],
                 [], {}, shown)
    _changes(c, who)
    return c


def _alike(left: list[str], right: list[str], shown: dict[str, str]) -> tuple[list[tuple[str, str]], bool]:
    """Ones in each list alone that are perhaps one and the same: a slip of the pen in a name, a code with other marks in it."""
    out = []
    marks: dict[str, str] = {}
    for x in right:
        marks.setdefault(re.sub(r"[\W_]+", "", shown[x].casefold()).lstrip("0"), x)
    out += [(x, marks[m]) for x in left if re.search(r"\d", shown[x]) and (m := re.sub(r"[\W_]+", "", shown[x].casefold()).lstrip("0")) in marks]
    p, q = ([x for x in side if not re.search(r"\d", shown[x])] for side in (left, right))
    for x in p[:MAX_ALIKE]:
        m = difflib.SequenceMatcher(None, "", shown[x].casefold())
        for y in q[:MAX_ALIKE]:
            m.set_seq1(shown[y].casefold())
            if m.real_quick_ratio() > 0.85 and m.quick_ratio() > 0.85 and m.ratio() > 0.85:
                out.append((x, y))
    return out, len(p) <= MAX_ALIKE and len(q) <= MAX_ALIKE


def _parts(c: Compared, who: dict[str, str]) -> Iterator[tuple[dict[str, list[dict]], dict[str, list[dict]]]]:
    """The rows of both lists by the one each is about, all at once when they are few, else a part of the ones at a time."""
    total = c.held[0].rows + c.held[1].rows
    if total <= IN_MEMORY:
        got: tuple[dict, dict] = ({}, {})
        for side, rows in zip((c.left, c.right), got):
            for row, _src in side.read():
                if row.get(c.by):
                    rows.setdefault(who[row[c.by]], []).append(row)
        yield got
        return
    parts = total // IN_MEMORY + 1
    disk = sqlite3.connect("")                          # a private file SQLite removes when it is closed
    try:
        disk.execute("PRAGMA journal_mode = OFF")
        disk.execute("CREATE TABLE r (part INTEGER, side INTEGER, one TEXT, cells TEXT)")
        for n, side in enumerate((c.left, c.right)):
            disk.executemany("INSERT INTO r VALUES (?, ?, ?, ?)", (
                (sum(map(ord, one)) % parts, n, one, json.dumps(row, ensure_ascii=False)) for row, _src in side.read() if row.get(c.by)
                for one in (who[row[c.by]],)))
        disk.execute("CREATE INDEX rp ON r (part)")
        for p in range(parts):
            got = ({}, {})
            for n, one, cells in disk.execute("SELECT side, one, cells FROM r WHERE part = ? ORDER BY rowid", (p,)):
                got[n].setdefault(one, []).append(json.loads(cells))
            yield got
    finally:
        disk.close()


def _distinct(rows: list[dict], col: str) -> list[str]:
    return list(dict.fromkeys(r[col] for r in rows if col in r))


def _changes(c: Compared, who: dict[str, str]) -> None:
    """What the rows of each one say in one list and not in the other, column by column; and names that may be two."""
    cols = [x for x in c.left.columns if x != c.by and x in c.right.columns and x not in rowfind._COUNTER]
    agree, differ = Counter(), Counter()                # of names on several rows of a list: a column's values one, or several
    doubt: list[tuple[int, str, str, list[str]]] = []
    for a, b in _parts(c, who):
        for n, rows in enumerate((a, b)):
            for one, rs in rows.items():
                if len(rs) > 1:
                    for col in (c.left, c.right)[n].columns:
                        if col == c.by or col in rowfind._COUNTER or not (vals := _distinct(rs, col)) or not all(map(_marks_one, vals)):
                            continue
                        if len(vals) > 1:
                            differ[n, col] += 1
                            if len(doubt) < 2000:
                                doubt.append((n, one, col, vals))
                        elif sum(col in r for r in rs) > 1:
                            agree[n, col] += 1
        for one in a:
            if one not in b:
                continue
            told: set[str] = set()
            for col in cols:
                x, y = _distinct(a[one], col), _distinct(b[one], col)
                if x == y:
                    continue
                how = _held_alike(x, y)
                before, now = " / ".join(x), " / ".join(y)
                if how == "same":
                    continue
                if how == "form":
                    at = c.form.setdefault(col, [0, (one, before, now)])
                    at[0] += 1
                    continue
                c.changed[col] = c.changed.get(col, 0) + 1
                ex = c.examples.setdefault(col, [])
                if len(ex) < 50:
                    ex.append((one, before, now))
                if not x or not y:
                    gone, came = c.blanked.get(col, (0, 0))
                    c.blanked[col] = (gone + (not y), came + (not x))
                c.said.setdefault(one, []).append(f"{c.left.columns[col]}: {_word(before)} -> {_word(now)}")
                told.add(col)
            if len(a[one]) > 1 or len(b[one]) > 1:
                _moved(c, one, a[one], b[one], [x for x in cols if x not in told])
    # an email or a phone number is one person's; another number only where nearly every name has one of its own, the same on all its rows
    own = {at: _own_number((c.left, c.right)[at[0]], c.by, at[1]) for at in {(d[0], d[2]) for d in doubt} if agree[at] >= max(2, 3 * differ[at])}
    c.doubted = [d for d in doubt if _contact(d[3]) or own.get((d[0], d[2]))]
    order = {x: n for n, x in enumerate(c.both)}
    for ex in c.examples.values():
        ex.sort(key=lambda e: order.get(e[0], 0))


def _moved(c: Compared, one: str, a: list[dict], b: list[dict], cols: list[str]) -> None:
    """Values that changed places between the rows of one name: January's 100 is February's now, and the name holds the same amounts as
    before. Rows that say the same are taken away, each of the others is held against the row of the other list it agrees with most, in
    words and dates before amounts, and what still differs in `cols` (columns whose values are all still there) is told with its row."""
    every = [x for x in c.left.columns if x != c.by and x in c.right.columns and x not in rowfind._COUNTER]
    if not cols:
        return
    left = Counter(tuple(_value(r.get(x, "")) for x in every) for r in b)
    gone = []
    for r in a:
        k = tuple(_value(r.get(x, "")) for x in every)
        if left[k]:
            left[k] -= 1
        else:
            gone.append((r, k))
    came = []
    for r in b:
        k = tuple(_value(r.get(x, "")) for x in every)
        if left[k]:
            left[k] -= 1
            came.append((r, k))
    if not gone or not came:
        return
    if len(gone) * len(came) > MAX_PAIRS:
        c.unpaired += 1
        return
    worth = [(1 if all(k[n][0] == "n" for _r, k in (*gone, *came) if k[n] != ("", "")) else 4) - n / 1000 for n in range(len(every))]
    near = sorted(((sum(w for w, x, y in zip(worth, k, m) if x == y), -i, -j) for i, (_r, k) in enumerate(gone) for j, (_s, m) in enumerate(came)),
                  reverse=True)
    # the columns that tell the rows of this name apart, with how often each value stands in them
    telling = {n: had for n, x in enumerate(every) if len(had := Counter(_value(q.get(x, "")) for q in a)) > 1}
    used: tuple[set, set] = (set(), set())
    counted: set[str] = set()
    for score, i, j in near:
        if score <= 0 or -i in used[0] or -j in used[1]:
            continue
        used[0].add(-i)
        used[1].add(-j)
        (r, k), (s, m) = gone[-i], came[-j]
        agree = [n for n in telling if k[n] == m[n] and r.get(every[n])]
        where = [r[every[n]] for n in ([n for n in agree if telling[n][k[n]] == 1][:1] or agree[:2])]
        mark = f" ({', '.join(v[:40] for v in where)})" if where else ""
        for x in cols:
            before, now = r.get(x, ""), s.get(x, "")
            if before == now or before and now and values.compare(before, now) != "other":
                continue
            if x not in counted:
                counted.add(x)
                c.changed[x] = c.changed.get(x, 0) + 1
            ex = c.examples.setdefault(x, [])
            if len(ex) < 50:
                ex.append((one, _word(before) + mark, _word(now) + mark))
            if len(c.said.setdefault(one, [])) < 40:
                c.said[one].append(f"{c.left.columns[x]}: {_word(before)}{mark} -> {_word(now)}{mark}")


@lru_cache(maxsize=65536)
def _value(v: str) -> tuple[str, object]:
    """A value as two rows are held against each other: "200" and "200.00" are one."""
    if not v:
        return "", ""
    n = values.to_number(v) if len(v) <= 40 and re.search(r"\d", v) and not values.to_date(v) else None
    return ("n", n) if n is not None else ("w", " ".join(v.casefold().split()))


def _held_alike(x: list[str], y: list[str]) -> str:
    """Two sets of values: "same", "form" (one of them written with less), "other"."""
    if not x or not y:
        return "same" if not x and not y else "other"
    form = False
    many = len(x) * len(y) > MAX_PAIRS                  # thousands of orders of one customer: each held against its like only
    for these, those in ((x, y), (y, x)):
        whole = set(those)
        near: dict[tuple, list[str]] = {}
        for w in those if many else ():
            near.setdefault(_value(w), []).append(w)
        for v in these:
            if v in whole:
                continue
            got = {values.compare(v, w) for w in (near.get(_value(v), ()) if many else those)}
            if "same" not in got:
                if "form" not in got:
                    return "other"
                form = True
    return "form" if form else "same"


def _phone(v: str) -> bool:
    """A number written as a phone number is ("(214) 555-0142"): ten bare digits may be a bank account, and one person has two."""
    return bool(re.fullmatch(r"[\d\s()+.-]{10,20}", v) and re.search(r"[\s()+.-]", v) and values.phone_key(v))


def _contact(vals: list[str]) -> bool:
    return all(values.email_of(v) for v in vals) or all(map(_phone, vals))


def _marks_one(v: str) -> bool:
    """A value that can tell two of one name apart: an email, a phone number, a code or number; no date, no amount."""
    return bool("@" in v or _phone(v) or re.fullmatch(r"[A-Za-z]{0,5}[-\s]?\d{2,}[\w-]*", v) and not values.to_date(v))


def _own_number(side: Side, by: str, col: str) -> bool:
    """Is a column each one's own number (a badge, a customer number), as far as the first rows say? 176 hours are many people's."""
    owners: dict[str, set] = {}
    for (r, _src), _n in zip(side.read(), range(SAMPLE)):
        if r.get(by) and r.get(col):
            owners.setdefault(r[col], set()).add(_one(r[by]))
    names = set().union(*owners.values()) if owners else set()
    return bool(names) and sum(len(x) == 1 for x in owners.values()) >= 0.95 * len(owners) and len(owners) >= 0.9 * len(names)


def _word(v: str) -> str:
    return f"{v} (unreadable)" if values.is_error(v) else v or "(blank)"


def told(c: Compared, mask: Callable[[str], str]) -> str:
    """The whole comparison in words: the lists as they are, "none" when one is empty."""
    name_of = lambda col: c.left.columns.get(col) or c.right.columns.get(col, "")  # noqa: E731

    def cell(col: str, v: str) -> str:
        return _word(mask(str(mask_value(column_token(name_of(col)), v)))[:80])

    def named(keys: list[str]) -> str:
        if not keys:
            return "none"
        return f"{len(keys):,}: " + "; ".join(cell(c.by, c.shown[x]) for x in keys[:MAX_NAMED]) + (
            f"; … and {len(keys) - MAX_NAMED:,} more (the saved result has them all)" if len(keys) > MAX_NAMED else "")

    l, r = mask(c.left.name), mask(c.right.name)
    others = [mask(n) for k, n in c.left.columns.items() if k in c.right.columns and k != c.by and k not in rowfind._COUNTER]
    out = [f"Compared by the column {mask(name_of(c.by))!r}, every row of both, each one counted once" + (
        f" (give by for another: {', '.join(others)[:300]})" if others else "") + ":"]
    out += [f"- {n}: {len(h.of):,} different in {h.rows:,} rows" + (f" (in #{s.item})" if s.item else "")
            for n, h, s in ((l, c.held[0], c.left), (r, c.held[1], c.right))]
    out += [f"Only in {l}: {named(c.only_left)}", f"Only in {r}: {named(c.only_right)}", f"In both: {len(c.both):,}"]
    for n, h in ((l, c.held[0]), (r, c.held[1])):
        if h.blank:
            out.append(f"{h.blank:,} row{'s' if h.blank > 1 else ''} of {n} {'have' if h.blank > 1 else 'has'} nothing in this column: in no list above.")
    if c.joined:
        out.append(f"Taken as one: " + "; ".join(" = ".join(cell(c.by, v) for v in vs[:4]) for vs in c.joined[:10]) + (
            f"; … {len(c.joined) - 10:,} more" if len(c.joined) > 10 else ""))
    if c.alike:
        out.append("Perhaps one and the same, written differently (counted as two above): " + "; ".join(
            f"{cell(c.by, c.shown[a])} / {cell(c.by, c.shown[b])}" for a, b in c.alike[:10]) + (
                f"; … {len(c.alike) - 10:,} more" if len(c.alike) > 10 else ""))
    if not c.alike_all:
        out.append(f"(Slips of the pen were looked for among the first {MAX_ALIKE} of each list only.)")
    if c.doubted:
        said = {}
        for n, one, col, vals in c.doubted:
            said.setdefault((n, one), []).append(f"{mask(name_of(col))} {' / '.join(cell(col, v) for v in vals[:4])}")
        out.append("These may be different people or things under one name (each counted once above): " + "; ".join(
            f"{cell(c.by, c.shown[one])} ({', '.join(what[:3])}; in {(l, r)[n]})" for (n, one), what in list(said.items())[:10]) + (
                f"; … {len(said) - 10:,} more" if len(said) > 10 else ""))
    for a, b, this in ((c.left, c.right, l), (c.right, c.left, r)):
        lone = [mask(n) for k, n in a.columns.items() if k not in b.columns]
        if lone:
            out.append(f"Columns only in {this}: {', '.join(lone)[:400]}")
    if c.counts:
        out.append(f"On another number of rows: {len(c.counts):,} (" + "; ".join(
            f"{cell(c.by, c.shown[x])}: {a} -> {b}" for x, a, b in c.counts[:CHANGES_SHOWN]) + ("; …" if len(c.counts) > CHANGES_SHOWN else "") + ")")
    if c.changed:
        out.append("What changed for those in both (left -> right):")
        few = sorted(c.changed.items(), key=lambda x: x[1])
        for col, n in few[:MAX_CHANGED]:
            gone, came = c.blanked.get(col, (0, 0))
            blank = "".join(f", {k:,} {w}" for k, w in ((gone, "now blank"), (came, "blank before")) if k)
            out.append(f"- {mask(name_of(col))}: {n:,} of {len(c.both):,}{blank}" + (" (" + "; ".join(
                f"{cell(c.by, c.shown[x])}: {cell(col, a)} -> {cell(col, b)}" for x, a, b in c.examples[col][:CHANGES_SHOWN]) + (
                    "; …" if n > CHANGES_SHOWN else "") + ")" if n <= max(CHANGES_SHOWN, len(c.both) // 3) else ""))
        if len(few) > MAX_CHANGED:
            out.append(f"- and {len(few) - MAX_CHANGED} more columns (the saved result says each change)")
    elif c.both and not c.unpaired:
        out.append("Nothing else changed for those in both.")
    if c.unpaired:
        out.append(f"{c.unpaired:,} of those in both {'stand' if c.unpaired > 1 else 'stands'} on so many rows that only the values of each column were "
                   "compared: which row holds which value was not compared.")
    if c.form:
        out.append("The same value written another way in one of them (no change): " + "; ".join(
            f"{mask(name_of(col))}: {n:,} (such as {cell(col, a)} and {cell(col, b)})" for col, (n, (_x, a, b)) in list(c.form.items())[:6]))
    return "\n".join(out)


def rows(c: Compared) -> tuple[list[str], Iterator[tuple[list, list[str]]]]:
    """The comparison as a table: each one, where it stands and what changed, with its sources."""
    def each() -> Iterator[tuple[list, list[str]]]:
        for keys, where in ((c.only_left, f"only in {c.left.name}"), (c.only_right, f"only in {c.right.name}"), (c.both, "in both")):
            for x in keys:
                src = list(dict.fromkeys([*c.held[0].src.get(x, []), *c.held[1].src.get(x, [])]))
                yield [c.shown[x], where, "; ".join(c.said.get(x, []))], src
    return [c.left.columns[c.by], "Where", "What changed"], each()
