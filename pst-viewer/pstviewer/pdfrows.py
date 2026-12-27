"""The rows of a PDF page's tables, where the page's plain text has lost them.

A PDF holds pieces of text with their places, in the order they were drawn. The plain text follows that order, so a table
drawn column by column gives all names, then all rates: which rate is whose is gone, and two files with their rates exchanged
read the same. Of 400 PDFs of a real office mailbox (invoices, timesheets, pay slips, certificates) 113 had such a page.

pypdf can also lay a page out by place. That is not used in place of the plain text: it mixes the two columns of a page set in
columns, leaves out turned text, and breaks sentences into gaps. So the plain text stays as it was (it is what is searched, quoted
and checked), and the rows are added under it, only for tables, and only where the plain text does not hold them:

    [Rows of the table on this page]
    Consultant | Bill rate | Pay rate
    Morgan | USD 75/hr |  | (an empty cell keeps its place)
"""
from __future__ import annotations

import re
import statistics

HEAD = "[The tables of this page, row by row]"
MIN_ROWS = 3            # two lines side by side are a letterhead, not a table
MAX_CELL = 60           # a column whose middle cell is longer is a column of prose
MAX_LINES = 400         # lines of one page looked at
MANY = 6                # cells on one line from which chance alone lines some up
LINE = 3                # points: pieces drawn nearer in height are on one line
NEAR = 2                # lines without cells inside a table (a wrapped cell, a heading): more end it
_CELL = re.compile(r"\S+(?: \S+)*")
_WORD = re.compile(r"\w|[$€£₹%✓✔☑]")
_SPACE = re.compile(r"\s+")


def _cells(line: str) -> list[tuple[int, int, str]]:
    """The pieces of a laid-out line that stand apart (two spaces or more between them), with their places."""
    return [(m.start(), m.end(), m.group(0)) for m in _CELL.finditer(line) if _WORD.search(m.group(0))]


def _columns(lines: list[list[tuple[int, int, str]]]) -> list[tuple[int, int]]:
    """The columns of a table: places that overlap are one column. [] when they run together (a cell over two columns)."""
    spans = sorted((a, b) for cells in lines for a, b, _t in cells)
    out: list[list[int]] = []
    for a, b in spans:
        if out and a < out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _row(cells: list[tuple[int, int, str]], cols: list[tuple[int, int]]) -> list[str] | None:
    """The cells in their columns, an empty one kept; None when two share one."""
    out = [""] * len(cols)
    for a, _b, t in cells:
        k = next((i for i, (x, y) in enumerate(cols) if x <= a < y), None)
        if k is None or out[k]:
            return None
        out[k] = t
    return out


def _hits(cells: list[tuple[int, int, str]], other: list[list[tuple[int, int, str]]]) -> float:
    """How many of a line's cells after the first begin or end where one of the other lines' cells does, as a share."""
    starts, ends = {a for x in other for a, _b, _t in x}, {b for x in other for _a, b, _t in x}
    return sum(any(a + d in starts or b + d in ends for d in (-1, 0, 1)) for a, b, _t in cells[1:]) / (len(cells) - 1)


def _lined_up(lines: list[list[tuple[int, int, str]]]) -> list[bool]:
    """Which lines are rows: their cells stand where the cells of a line near by do. The words of a justified sentence stand apart
    too, each line's in places of its own: many of them meet some cell by chance, so a line of many is held against one line."""
    out = []
    for k, cells in enumerate(lines):
        near = [lines[j] for j in range(max(0, k - 3), min(len(lines), k + 4)) if j != k and len(lines[j]) >= 2]
        out.append(len(cells) >= 2 and bool(near) and (_hits(cells, near) >= 0.5 if len(cells) < MANY else
                                                       max(_hits(cells, [x]) for x in near) >= 0.8))
    return out


def _blocks(lines: list[list[tuple[int, int, str]]]) -> list[list[list[tuple[int, int, str]]]]:
    """Runs of lines that are rows, with the few lines between them that belong to one (a wrapped cell)."""
    out, run, gap = [], [], []
    for cells, lined in zip(lines, _lined_up(lines)):
        if lined:
            run += gap + [cells]
            gap = []
        elif run and len(gap) < NEAR:
            gap.append(cells)
        elif run:
            out.append(run)
            run, gap = [], []
    return [b for b in [*out, run] if sum(len(c) >= 2 for c in b) >= MIN_ROWS]


def _is_table(block: list[list[tuple[int, int, str]]]) -> bool:
    """Short cells side by side: no page of prose set in columns, whose lines are long on both sides."""
    side = [c for c in block if len(c) >= 2]
    long = [statistics.median(len(c[k][2]) for c in side if len(c) > k) for k in range(min(4, max(map(len, side))))]
    return sum(n > MAX_CELL for n in long) <= 1 and min(long) <= MAX_CELL / 2


def _held(plain: str, block: list[list[tuple[int, int, str]]]) -> bool:
    """Does the plain text hold these rows: each one's cells one after the other, with nothing of another between them?"""
    text = _SPACE.sub("", plain)
    lost = 0
    for cells in block:
        if len(cells) < 2:
            continue
        lost += "".join(_SPACE.sub("", t) for _a, _b, t in cells) not in text
    return lost < 2


class Heights:
    """Given to pypdf while it reads a page's plain text: the height each piece is drawn at, in the order they are drawn."""

    def __init__(self) -> None:
        self.at: list[float] = []

    def __call__(self, text: str, cm, tm, _font, _size) -> None:
        if text.strip():
            self.at.append(tm[4] * cm[1] + tm[5] * cm[3] + cm[5])

    def may_have_lost_rows(self) -> bool:
        """Was a line of the page gone back to after another one was drawn? Only then can its cells stand apart in the plain text. This
        spares three of five pages the laying out, which takes as long as reading them."""
        seen, last = set(), None
        for y in self.at:
            line = round(y / LINE)
            if line != last and line in seen:
                return True
            seen.add(line)
            last = line
        return False


def rows(plain: str, laid: str) -> str:
    """The rows to add under a page's plain text, or "" when it has no table or holds its rows as they stand.
    plain: the page's plain text; laid: the same page laid out by place."""
    lines = [_cells(x) for x in laid.split("\n")[:MAX_LINES] if x.strip()]
    out: list[str] = []
    for block in _blocks(lines):
        if not _is_table(block) or _held(plain, block):
            continue
        cols = _columns([c for c in block if len(c) >= 2])
        most = max(map(len, block))
        for cells in block:
            row = _row(cells, cols) if len(cols) >= most else None
            out.append(" | ".join(row if row is not None else [t for _a, _b, t in cells]).strip())
        out.append("")
    return "\n".join([HEAD, *out]).strip() if out else ""
