"""Download an answer as Excel, CSV, PDF, Word, a web page, Markdown, plain text or JSON.

Every file holds what the chat shows, in the same order: the question as its title, the answer's words (headings,
paragraphs, bold, lists), every table where it stands, then the emails the answer cites as a numbered Sources list
(S.No, Date, From, To, Subject; in the order of its [1] [2]). Every table starts with one S.No column: a column the
AI numbered its rows with ("#", "No.", "S.No" holding 1, 2, 3 …) is left out, never shown beside it. Nothing the
program made up is added: no status line, no "how this was made", no internal ids; a value no email showed stays
blank, and a value not read yet says so in grey, as the chat does. An unfinished answer is marked partial in the file
name.

Excel lays the Answer sheet out like a document (the words over the width of the widest table, each table formatted,
one even blank row between blocks, a lone table's header kept in view and printed on every page); an answer with two
or more tables also has each on a sheet of its own, to sort and filter. CSV holds the data only: the main table, or
the words of an answer that has none (with no [1] marks, as it has no Sources list). Plain text fits 110 characters a
line: a table too wide for that is written as one block of "Field   value" lines per row. PDF and Word use Letter
paper; a table too wide for it is laid out the same way, never on larger paper or in tiny type. A column the AI gave
is kept even when every value in it is blank, as the chat shows it.
"""

from __future__ import annotations

import csv
import io
import json
import re
import textwrap
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from html import escape

from . import askjob, docxdoc, pdfdoc, table, textutil, xlsx
from .askstore import STATIC_KINDS, AskStore, is_static
from .export import csv_cell
from .pdfdoc import Grid, Para

DONE_STATES = ("done",)
DIRECTORY_NOTE = "Built from email headers and attachments, no AI."
# A list built from the headers that the AI then changed (the question's "everyone except acmetalent", or a
# message typed after it): its rows went to the AI, so the chat never says "no AI".
AI_CHANGED_NOTE = ("Built from email headers and attachments; then changed by the AI as asked, after it was sent "
                   "the list's columns and first rows.")
# The AI was sent the list for a change ("now the vendors") but made none to the list: never "changed"
AI_UNCHANGED_NOTE = ("Built from email headers and attachments. The AI was sent the list's columns and first rows "
                     "for a change, and did not change this list.")
ALL = 10 ** 9
MAX_TZ_MIN = 14 * 60
SNO = "S.No"                  # the row number every table in every file starts with, as the chat's do
MAX_DOC_ROWS = 5_000          # rows of the answer's table a PDF or Word file holds; the other files hold them all
MAX_DOC_SOURCES = 2_000       # source emails listed at the end of a PDF or Word file
SOURCE_COLUMNS = [SNO, "Date", "From", "To", "Subject"]
NO_EMAIL = "(this email is no longer in the mailbox)"


def _tz(tz_offset_min: int) -> timezone:
    return timezone(timedelta(minutes=max(-MAX_TZ_MIN, min(MAX_TZ_MIN, int(tz_offset_min or 0)))))


def _now_local(tz_offset_min: int) -> datetime:
    return datetime.fromtimestamp(time.time(), _tz(tz_offset_min))


def _state(store: AskStore) -> dict:
    ask_dir = getattr(store, "ask_dir", None) or getattr(store, "dir", None)
    if ask_dir is None:
        return {}
    try:
        return AskStore.read_state(ask_dir) or {}
    except (OSError, ValueError):
        return {}


def _directory(store: AskStore) -> bool:
    """Rows stored whole (a directory, a list of emails, a written answer's emails): finished once built."""
    return is_static(store, store.plan())


def _list(store: AskStore) -> bool:
    """A list built from the headers with no AI (a directory, a list of emails)."""
    plan = store.plan()
    return (plan is not None and plan.route in ("directory", "mails", "files")) or store.get("kind") in STATIC_KINDS


def _ai_used(store: AskStore) -> bool:
    try:
        return int((store.usage_totals() or {}).get("requests") or 0) > 0
    except Exception:
        return False


def ai_changed(store: AskStore, v: int | None = None) -> bool:
    """A list built with no AI that the AI then narrowed or changed: a version it made (origin "ai") is in the
    chain of version v (the version shown when None). Sent to the AI with nothing changed is not "changed"."""
    if not _list(store):
        return False
    try:
        return any(ver.get("origin") == "ai" for ver in store.chain(store.current_v() if v is None else v))
    except Exception:
        return False


def _how_built(store: AskStore, v: int | None) -> str | None:
    """How a list was made, for the file's How and Note: no AI, changed by the AI, or sent to it and not changed
    (None for anything else, which the AI read)."""
    if not _list(store):
        return None
    if not _ai_used(store):
        return DIRECTORY_NOTE
    if ai_changed(store, v):
        return AI_CHANGED_NOTE
    # made without the AI, and the list shown is still that list: what was later sent to the AI for a message
    # typed after it is a separate, dated fact (ai_sent_lines), never a rewrite of how the list was made
    return DIRECTORY_NOTE if ai_sends(store) else AI_UNCHANGED_NOTE


def _agent(store: AskStore) -> bool:
    """An answer the AI looked up itself (askagent)."""
    a = store.get("answer")
    return isinstance(a, dict) and bool(a.get("agent"))


def _agent_words(store: AskStore) -> bool:
    """An answer in words the AI looked up itself, with no table of its own: its rows are only the emails it
    cites, kept for Sources and the zip of its emails."""
    a = store.get("answer")
    return isinstance(a, dict) and bool(a.get("agent")) and not a.get("table")


_MADE_UP_TEXT = re.compile(r"[\d,]+ (?:rows?|emails?)\.")


def _own_words(store: AskStore) -> bool:
    """An answer the AI looked up that has words of its own beside its table (not only the "12 rows." line a table
    alone is led by)."""
    answer = store.get("answer") or {}
    if not (isinstance(answer, dict) and answer.get("agent")):
        return False
    if "own_text" in answer:
        return bool(answer["own_text"])
    text = str(answer.get("text") or "").strip()
    return bool(text) and not _MADE_UP_TEXT.fullmatch(text)


def _row_item(row: dict) -> int | None:
    for cell in (row.get("cells") or {}).values():
        for s in (cell or {}).get("src") or [] if isinstance(cell, dict) else []:
            if isinstance(s, dict) and isinstance(s.get("item_id"), int):
                return s["item_id"]
    return None


_MD_RULE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")          # "---", "***", "___": a line across, not words
_PIPE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_PIPE_RULE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")


def _plain_marks(line: str) -> str:
    """**bold**, *italic*, _italic_ and `code` as their words (a star or underscore inside a word stays)."""
    return _soft_marks(line).replace("**", "")


def _soft_marks(line: str) -> str:
    """*italic*, _italic_ and `code` as their words; **bold** kept (Markdown and the web page show it bold)."""
    line = re.sub(r"(^|[^\w*])\*(?=[^\s*])([^*\n]*?[^\s*]|[^\s*])\*(?![\w*])", r"\1\2", line)
    line = re.sub(r"(^|[^\w])_(?=\S)([^_\n]*?\S|\S)_(?!\w)", r"\1\2", line)
    return re.sub(r"`([^`\n]+)`", r"\1", line)


# "<br>" (gpt-oss joins two values with it, in a cell or a line): a line break, never the tag as text
_BR = re.compile(r"(?i)<\s*br\s*/?\s*>")
# a markdown link: its words, and the address when it is not them ("[the email](https://…)"); never a cite ("[1]")
_MD_LINK = re.compile(r"\[([^\]\n]{1,200})\]\(\s*((?:https?://|mailto:)[^\s()<>]{1,500})\s*\)", re.I)


def _plain_links(text: str) -> str:
    """An answer's markdown links as their words (and address), "\\$70" as "$70" (askagent reads new answers so
    before they are checked; an answer stored before still has them)."""
    def link(m: re.Match) -> str:
        words, target = m.group(1).strip(), m.group(2)
        address = target[7:] if target.lower().startswith("mailto:") else target
        return words if address.casefold() in words.casefold() else f"{words} ({address})"
    return _MD_LINK.sub(link, str(text or "")).replace("\\$", "$")


def _pipe_cells(line: str) -> list[str]:
    """"| a | b |" as its cells; "\\|" is a "|" inside a cell, "<br>" a line break in it."""
    t = line.strip()
    t = t[1:] if t.startswith("|") else t
    out, cur, closed, i = [], "", False, 0

    def cell(x: str) -> str:
        return "\n".join(p.strip() for p in _BR.split(_plain_marks(x.strip())) if p.strip())

    while i < len(t):
        c = t[i]
        if c == "\\" and t[i + 1:i + 2] == "|":
            cur, closed, i = cur + "|", False, i + 2
            continue
        if c == "|":
            out.append(cell(cur))
            cur, closed = "", True
        else:
            cur += c
            closed = closed and not c.strip()
        i += 1
    if not closed or cur.strip():
        out.append(cell(cur))
    return out


class Block(str):
    """A paragraph of an answer as a file shows it: its words (marks dropped; a list item with its "• ", "– " or
    "1. "), and what it is, as the chat shows it: kind "p" (a paragraph), "h" (a heading, its level), "li" (a list
    item: its depth under other items, its marker "-" or "3.", body its words after the marker) or "quote"; md:
    its words with their **bold** kept (Markdown and the web page show it)."""
    kind = "p"
    level = 0
    depth = 0
    marker = ""
    body = ""
    md = ""

    def __new__(cls, text: str, kind: str = "p", *, level: int = 0, depth: int = 0, marker: str = "",
                body: str | None = None, md: str | None = None):
        b = super().__new__(cls, text)
        b.kind, b.level, b.depth, b.marker = kind, level, depth, marker
        b.body = str(text) if body is None else body
        b.md = b.body if md is None else md
        return b

    def again(self, change) -> "Block":
        """The same block with change() made to its words (days written out, a line of it)."""
        return Block(change(str(self)), self.kind, level=self.level, depth=self.depth, marker=self.marker,
                     body=change(self.body), md=change(self.md))


def agent_blocks(text: str) -> list:
    """An answer the AI looked up, as the blocks of a file: a paragraph (its lines joined by "\n", so a drafted
    email keeps its shape), a heading's words, a list item ("• x", "1. x", one nested under it "– x"), a quote, or a
    table the text holds (a list of rows, its header first, every row as wide as the widest). Each is a Block: what
    it is (heading, item and how deep, quote) is kept for files that show it. **bold**, *italic* and `code` marks,
    "> " before a quote and "---" lines are dropped from its words; the [1] [2] that point to Sources stay."""
    out: list = []
    para: list[str] = []
    quoted = False
    pipe: list[str] = []
    item_open = False
    depths: list[int] = []          # the indents of the list items open, outermost first

    def flush_para() -> None:
        if para:
            words = "\n".join(para)
            out.append(Block(_plain_marks(words), "quote" if quoted else "p", md=_soft_marks(words)))
            para.clear()

    def flush_pipe() -> None:
        rows = [_pipe_cells(ln) for ln in pipe if not _PIPE_RULE.match(ln)]
        pipe.clear()
        if len(rows) >= 2:
            width = max(len(r) for r in rows)
            out.append([r + [""] * (width - len(r)) for r in rows])
        elif rows:
            out.append(Block(" | ".join(c for c in rows[0] if c)))

    lines: list[str] = []
    for raw in _plain_links(text).split("\n"):
        raw = raw.replace("\t", "    ")
        if _PIPE_ROW.match(raw.strip()):
            lines.append(raw)           # a "<br>" in a cell is a line break in that cell (_pipe_cells)
        else:                           # in a line: the words after it on a line of their own, under it
            lines += _BR.sub("\n" + " " * (len(raw) - len(raw.lstrip()) + 2), raw).split("\n")
    for raw in lines:
        line = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if not line:
            flush_para()
            flush_pipe()
            item_open = False
            continue
        if _PIPE_ROW.match(line):
            flush_para()
            pipe.append(line)
            item_open = False
            continue
        flush_pipe()
        if _MD_RULE.match(line):
            flush_para()
            item_open, depths = False, []
            continue
        quote = re.match(r"^>\s?(.*)$", line)
        if quote:
            line = quote.group(1).strip()
            if not line:
                continue
        if bool(quote) != quoted:
            flush_para()            # a quote is a paragraph of its own
            quoted = bool(quote)
        head = re.match(r"^(#{1,6})\s+(.*)$", line)
        item = re.match(r"^([-*•])\s+(.*)$", line)
        numbered = re.match(r"^(\d{1,3}[.)])\s+(.*)$", line)
        if head or ((item or numbered) and not quote):
            flush_para()
            if head:
                out.append(Block(_plain_marks(head.group(2)), "h", level=len(head.group(1)),
                                 md=_soft_marks(head.group(2))))
                depths = []
            else:
                while depths and indent < depths[-1] - 1:
                    depths.pop()
                if not depths or indent >= depths[-1] + 2:
                    depths.append(indent)
                depth = len(depths) - 1
                words = (item or numbered).group(2)
                marker = "-" if item else numbered.group(1).replace(")", ".")
                shown = (("– " if depth else "• ") + _plain_marks(words) if item else
                         ("    " * min(depth, 1)) + numbered.group(1) + " " + _plain_marks(words))
                out.append(Block(shown, "li", depth=depth, marker=marker, body=_plain_marks(words),
                                 md=_soft_marks(words)))
            item_open = not head
            continue
        if item_open and indent >= 2 and not para and out and isinstance(out[-1], Block):
            last = out[-1]          # an item's next line, indented under it
            out[-1] = Block(last + "\n" + _plain_marks(line), "li", depth=last.depth, marker=last.marker,
                            body=last.body + "\n" + _plain_marks(line), md=last.md + "\n" + _soft_marks(line))
            continue
        item_open = False
        if not indent:
            depths = []
        para.append(line)
    flush_para()
    flush_pipe()
    return out


def _table_lines(rows: list[list[str]]) -> list[str]:
    """A table in the text as lines for a file that holds one table only: one per row, each value with its
    column ("Name: Ravi Kumar · Start: Mar 3, 2026"); two values in a cell joined by "; "."""
    head, body = rows[0], rows[1:]
    return [" · ".join(f"{h}: {_one_line(c)}" if h else _one_line(c) for h, c in zip(head, r) if c) for r in body]


def _one_line(value) -> str:
    """A cell's two values on two lines ("Lucas Ferrante\nNoor Valencia") as one line, for a file whose cells hold
    one: "Lucas Ferrante; Noor Valencia"."""
    return "; ".join(x.strip() for x in str(value if value is not None else "").split("\n") if x.strip())


def _text_line(b) -> str:
    """A block as a line of a plain file: an item under another indented under it, a quote with "> "."""
    if getattr(b, "kind", "") == "li":
        pad = "   " * int(getattr(b, "depth", 0) or 0)
        first, *rest = str(b).split("\n")
        return "\n".join([pad + first.lstrip(), *(pad + "  " + x for x in rest)])
    if getattr(b, "kind", "") == "quote":
        return "\n".join("> " + x for x in str(b).split("\n"))
    return str(b)


def left_out_note(store: AskStore) -> str | None:
    """What the conversations read left out, counted: "12 emails in long conversations were not read." (None
    when nothing was)."""
    try:
        return askjob.left_out_note(askjob.left_out(store))
    except Exception:           # a note only; the file stands without it
        return None


def ai_sends(store: AskStore) -> list[dict]:
    """Each time this list went to the AI (refine.AI_SENT): {"n", "sent_rows", "columns", "at"}."""
    try:
        sent = store.get("ai_sent")
    except Exception:
        return []
    return [x for x in sent if isinstance(x, dict)] if isinstance(sent, list) else []


def understood(store: AskStore, v: int | None = None) -> list[dict]:
    """The "What I understood" chips of version v (the one shown when None). A list the AI changed is no longer
    "no AI", and one only sent to it says the AI did not change it: its "Built from" says which."""
    chips = [c for c in store.get("understood") or [] if isinstance(c, dict)]
    how = _how_built(store, v)
    if how is None or how == DIRECTORY_NOTE:
        return chips
    tail = ", then changed by the AI" if how == AI_CHANGED_NOTE else "; the AI was sent the list and did not change it"
    out = []
    for c in chips:
        value = c.get("v")
        if c.get("k") == "Built from" and isinstance(value, str) and value.endswith(", no AI"):
            c = {**c, "v": value[:-len(", no AI")] + tail}
        out.append(c)
    return out


def not_narrowed(store: AskStore, *, file: bool = False) -> str | None:
    """The question asked for some of the people, but its list could not be narrowed: what the chat (or a file)
    says about it, kept with the question so later changes keep it."""
    info = store.get("not_narrowed")
    return askjob.not_narrowed_file(info) if file else askjob.not_narrowed_note(info)


def _progress(store: AskStore) -> dict:
    """Conversations matched (within the cap), read, not read and not readable, counted from the store."""
    ranked = store.ranked()
    units = store.units()
    by_conv: dict[str, list[str]] = {}
    for u in units:
        by_conv.setdefault(u.conv, []).append(u.status)
    total = sum(1 for r in ranked if r.status != "over_cap")
    read = sum(1 for r in ranked if r.status == "unit" and by_conv.get(r.conv)
               and all(s in ("read", "failed") for s in by_conv[r.conv]))
    failed = sum(1 for r in ranked if r.status == "unit" and "failed" in by_conv.get(r.conv, []))
    over = sum(1 for r in ranked if r.status == "over_cap")
    return {"total": total, "read": read, "failed": failed, "over_cap": over, "unread": total - read}


def is_partial(store: AskStore) -> bool:
    """True while the ask is unfinished or anything matched is still unread."""
    if _directory(store):
        state = _state(store).get("state")
        return state not in (None, "done")
    state = _state(store).get("state")
    p = _progress(store)
    return state not in DONE_STATES or p["unread"] > 0 or p["over_cap"] > 0


# The file an answer downloads as: its extension (and for a zip, what it holds)
EXTENSIONS = {"xlsx": "xlsx", "csv": "csv", "pdf": "pdf", "docx": "docx", "json": "json", "txt": "txt",
              "html": "html", "md": "md", "emails": "zip", "attachments": "zip"}


def file_name(store: AskStore, fmt: str, *, tz_offset_min: int = 0) -> str:
    """ask-YYYYMMDD-HHMM[-partial].xlsx|csv|pdf|docx|json|txt|html|md, or ask-...-emails.zip and
    ask-...-attachments.zip, in the browser's local time."""
    ext = EXTENSIONS.get(fmt, "xlsx")
    what = f"-{fmt}" if ext == "zip" else ""
    stamp = _now_local(tz_offset_min).strftime("%Y%m%d-%H%M")
    return f"ask-{stamp}{'-partial' if is_partial(store) else ''}{what}.{ext}"


# ------------------------------------------------------------------------------------------------ what a file holds

def _visible(columns: list[dict]) -> list[dict]:
    return [c for c in columns if not c.get("hidden")]


def _ask_tz(store: AskStore) -> int:
    return textutil.tz_minutes(store.get("tz_min"))


def _answer(store: AskStore) -> dict:
    a = store.get("answer")
    return a if isinstance(a, dict) else {}


class Muted(str):
    """A cell the chat shows in grey: a value not read yet ("Reading…", "Waiting for Start", "Not read yet")."""


@dataclass
class Table:
    """A table as every file shows it: S.No first, then its columns; each cell's words as the chat shows them ("" a
    blank, a Muted value not read yet). kinds: "sno", "date", "number" or "text" per column (Excel, CSV and JSON keep
    dates as dates and numbers as numbers). total: the rows it has (more than rows when a PDF holds fewer)."""
    columns: list[str]
    rows: list[list[str]]
    kinds: list[str]
    title: str = ""
    main: bool = False
    total: int = 0

    def align(self) -> list[str]:
        return ["center" if k == "sno" else "right" if k == "number" else "left" for k in self.kinds]

    def muted(self) -> set:
        return {(r, c) for r, row in enumerate(self.rows) for c, x in enumerate(row) if isinstance(x, Muted)}

    def formats(self) -> list[str | None]:
        """How Excel shows each number column, as its cells are written: "1,250" with its comma ("#,##0"), "4.50"
        with its two decimals ("0.00"); None: as Excel shows any number."""
        return [_number_format([r[i] for r in self.rows]) if k == "number" else None
                for i, k in enumerate(self.kinds)]


@dataclass
class Doc:
    """An answer as its files show it: the question, its blocks (words as Block, tables as Table) in the chat's
    order, its Sources ({"n", "date", "from", "to", "subject"}), and the rows Excel adds on sheets of their own (the
    chat's "Needs a look" and "Outside the dates" tabs, when they hold rows)."""
    title: str
    blocks: list = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    extra: list[Table] = field(default_factory=list)

    @property
    def tables(self) -> list[Table]:
        return [b for b in self.blocks if isinstance(b, Table)]

    @property
    def primary(self) -> Table | None:
        """The table a CSV holds and Excel filters: the answer's own, else the first the AI wrote (the largest when
        the first is a small one of two rows or fewer)."""
        tables = self.tables
        own = [t for t in tables if t.main]
        if own:
            return own[0]
        if not tables:
            return None
        big = max(tables, key=lambda t: len(t.rows))
        return big if len(tables[0].rows) <= 2 and len(big.rows) > len(tables[0].rows) else tables[0]


# --- a column the AI numbered its rows with ("#", "No.", "S.No", "Sr. No", "Sl. No", "Serial", "Sr")
_SERIAL_HEADS = {"#", "no", "nos", "no#", "sno", "s#", "srno", "slno", "sr", "sl", "serial", "serialno",
                 "serialnumber", "sn"}


def _serial_column(head: str, cells: list[str]) -> bool:
    """Is this first column the AI's own row numbers (the files number every table with S.No)? Its cells are 1, 2,
    3 … in row order ("1." and "1)" too), or blank where the check left a number out; "Rank" only when it is exactly
    1 to N."""
    h = re.sub(r"[\s._:\-()]+", "", str(head or "").casefold())
    vals = [re.sub(r"[.)]+$", "", str(c or "").strip()) for c in cells]
    if not vals:
        return False
    exact = all(v == str(n) for n, v in enumerate(vals, 1))
    if h == "rank":
        return exact
    if h not in _SERIAL_HEADS:
        return False
    if all(not v or v == str(n) for n, v in enumerate(vals, 1)):
        return True
    # numbers the check left out of most rows (the emails' own numbers the AI put there): not the answer's words
    return all(not v or v.isdigit() for v in vals) and 2 * sum(1 for v in vals if not v) >= len(vals)


# --- dates and numbers kept as such
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), 1)}
_NUMBER = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")


def as_date(text) -> date | None:
    """A cell that is a day: "2024-06-30", "Jun 30, 2024", "30 June 2024" or "6/30/2024" (month first)."""
    t = str(text or "").strip()
    if not t or len(t) > 20:
        return None
    try:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.fullmatch(r"([A-Za-z]{3,9})\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})", t)
        if m and m[1][:3].casefold() in _MONTHS:
            return date(int(m[3]), _MONTHS[m[1][:3].casefold()], int(m[2]))
        m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)? ([A-Za-z]{3,9})\.?,? (\d{4})", t)
        if m and m[2][:3].casefold() in _MONTHS:
            return date(int(m[3]), _MONTHS[m[2][:3].casefold()], int(m[1]))
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
        if m:
            return date(int(m[3]), int(m[1]), int(m[2]))
    except ValueError:
        return None
    return None


def as_number(text) -> int | float | None:
    """A cell that is a plain number ("30", "1,250", "4.5"); an amount with a unit ("$66/hr", "45%") or a number
    that starts with 0 ("07030", an id) stays text."""
    t = str(text or "").strip()
    if not _NUMBER.fullmatch(t):
        return None
    whole = t.lstrip("-").split(".")[0].replace(",", "")
    if (len(whole) > 1 and whole.startswith("0")) or len(whole) > 15:
        return None
    return float(t.replace(",", "")) if "." in t else int(t.replace(",", ""))


MOSTLY = 0.8        # a column is of dates (or numbers) when at least this share of its filled cells are
# a count with a word about it ("0 (mentioned in 2 emails)", "12 (3 unread)"): a number column's cell all the same
_NOTED_NUMBER = re.compile(r"(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*\([^()]*\)")


def _kind(values: list) -> str:
    """What most of a column's filled cells are: "date", "number" or "text". A count with a word about it ("0
    (mentioned in 2 emails)") counts as a number, so a column of counts stays one however many of them carry a note;
    each such cell keeps its words (typed)."""
    vals = [v for v in values if v and not isinstance(v, Muted)]
    if not vals:
        return "text"
    if sum(1 for v in vals if as_date(v)) >= MOSTLY * len(vals):
        return "date"
    plain = sum(1 for v in vals if as_number(v) is not None)
    noted = sum(1 for v in vals if _NOTED_NUMBER.fullmatch(str(v).strip()))
    if plain and plain + noted >= MOSTLY * len(vals):
        return "number"
    return "text"


def _number_format(values: list) -> str | None:
    """The number format of a column as its numbers are written: with thousands commas when any has one ("1,250"),
    with as many decimals as the most precise ("4.50": two); None for whole numbers written plainly."""
    texts = [str(v).strip() for v in values if v and not isinstance(v, Muted) and as_number(v) is not None]
    grouped = any("," in t for t in texts)
    decimals = min(6, max((len(t.split(".", 1)[1]) for t in texts if "." in t), default=0))
    if not grouped and not decimals:
        return None
    return ("#,##0" if grouped else "0") + ("." + "0" * decimals if decimals else "")


def typed(value, kind: str):
    """A cell as Excel, CSV and JSON keep it: a number, a day, or its words (None: blank)."""
    if value is None or value == "":
        return None
    if isinstance(value, Muted):
        return value
    if kind == "sno":
        return int(value)
    if kind == "date":
        return as_date(value) or value
    if kind == "number":
        n = as_number(value)
        return value if n is None else n
    return value


def _make_table(columns: list, rows: list[list], *, kinds: list[str] | None = None, title: str = "",
                main: bool = False, total: int | None = None, own: bool = True) -> Table:
    """A table with S.No first. own: the AI wrote it, so a first column of its own row numbers is left out."""
    width = max([len(columns)] + [len(r) for r in rows])
    columns = [str(c if c is not None else "") for c in columns] + [""] * (width - len(columns))
    rows = [list(r) + [""] * (width - len(r)) for r in rows]
    if own and width > 1 and _serial_column(columns[0], [r[0] for r in rows]):
        columns, rows = columns[1:], [r[1:] for r in rows]
        kinds = kinds[1:] if kinds else None
    # a column blank in every row (the check left out every value of it) stays, blank, as the chat shows it
    if not kinds:
        kinds = [_kind([r[i] for r in rows]) for i in range(len(columns))]
    return Table([SNO] + columns, [[str(n)] + r for n, r in enumerate(rows, 1)], ["sno"] + list(kinds), title, main,
                 len(rows) if total is None else total)


# --- the answer's own table (the rows the chat shows under it)
_UNREAD = (table.READING, table.WAITING, table.NOT_READ_YET)


def _cell_text(col: dict, cell: dict | None) -> str:
    """A cell as the chat shows it: blank where no email showed the value, a day written out, grey words for a
    value not read yet."""
    if not cell:
        return ""
    v = cell.get("v")
    text = "" if v is None else str(v)
    if cell.get("flag") in ("missing", "pending"):
        return Muted(text) if text in _UNREAD else ""
    if col.get("field") in table.DATE_FIELDS and cell.get("flag") != "edited":
        iso = table._iso(str(cell.get("norm") or ""))
        if iso:
            return _day_text(date.fromisoformat(iso))
    return _days_in(text)


def _grid_table(columns: list[dict], rows: list[dict], *, own: bool, main: bool = False, total: int | None = None,
                title: str = "", reason: bool = False) -> Table:
    vis = _visible(columns)
    cells = [[_cell_text(c, r["cells"].get(c["key"])) for c in vis] for r in rows]
    kinds = ["date" if c.get("field") in table.DATE_FIELDS else _kind([row[i] for row in cells])
             for i, c in enumerate(vis)]
    labels = [c["label"] for c in vis]
    if reason:
        labels.append("Why")
        kinds.append("text")
        cells = [row + [_why(r.get("reason"))] for row, r in zip(cells, rows, strict=True)]
    return _make_table(labels, cells, kinds=kinds, title=title, main=main, total=total, own=own)


def _why(reason) -> str:
    """Why a row is outside the dates, as the files say it: "Java not mentioned for this job" (never the words "not
    stated", which the files never use)."""
    return re.sub(r"(?i)\bnot stated\b", lambda m: "Not mentioned" if m.group(0)[0] == "N" else "not mentioned",
                  str(reason or ""))


def _words(text: str) -> list:
    """An answer's words as blocks, each table in them a Table with its S.No."""
    out: list = []
    for b in agent_blocks(text):
        if isinstance(b, list):
            out.append(_make_table(b[0], [[_days_in(c) for c in r] for r in b[1:]]))
        else:
            out.append(b.again(_days_in))
    return out


_BOLD_LINE = re.compile(r"\*\*([^*\n]+?)\*\*\s*:?")


_CITE_MARKS = re.compile(r"\s*\[\d+\]")


def _name_tables(blocks: list) -> None:
    """Each table's title: the heading (or a bold line of its own, "**Larkspur Tech**") above it, else the short
    line that leads into it ("The newest emails:")."""
    label, prev = "", None
    for b in blocks:
        if isinstance(b, Table):
            lead = _CITE_MARKS.sub("", str(prev or "")).strip()
            if (not label and isinstance(prev, Block) and prev.kind == "p" and lead.endswith(":") and len(lead) <= 60
                    and "\n" not in lead):
                label = lead.rstrip(":").strip()
            b.title = b.title or label
            label = ""
        elif b.kind == "h":
            label = _CITE_MARKS.sub("", str(b)).strip()
        elif b.kind == "p" and _BOLD_LINE.fullmatch((b.md or "").strip()):
            label = _CITE_MARKS.sub("", str(b)).strip().rstrip(":").strip()
        prev = b


def _rows_cite(store: AskStore, answer: dict) -> bool:
    """Do the rows of the answer's table cite emails of their own (a table the AI wrote, a table read from the
    emails), listed in Sources after the ones its words cite? A list of emails, people or files is itself the
    emails."""
    if answer.get("agent"):
        return bool(answer.get("table")) and not answer.get("listed") and bool(store.get("agent_table"))
    plan = store.plan()
    return not is_static(store, plan)


def _names(text) -> str:
    """"Rhea Castellan <rhea@bluepeak.test>, Ben <ben@y.test>" as "Rhea Castellan, Ben" (an address alone stays)."""
    t = str(text or "")
    return re.sub(r'"?([^",<>;]+?)"?\s*<[^<>\s]+@[^<>\s]+>', r"\1", t).strip() or t.strip()


def _source_row(s: dict, n: int, tz: int) -> dict:
    if not s or not (s.get("date") or s.get("sender") or s.get("subject")):
        return {"n": n, "date": None, "from": "", "to": "", "subject": NO_EMAIL}
    day = textutil.email_day(s.get("date") or "", tz)
    return {"n": n, "date": date.fromisoformat(day) if day else None, "from": _names(s.get("sender")),
            "to": _names(s.get("recipients")), "subject": str(s.get("subject") or "(no subject)")}


def _sources(store: AskStore, answer: dict, rows: list[dict], with_rows: bool) -> tuple[list[dict], dict[int, int]]:
    """The emails the answer cites, numbered as its [1] [2] are, then each other email its points or its rows came
    from (once each); and each email's number."""
    tz = _ask_tz(store)
    out: list[dict] = []
    number: dict[int, int] = {}

    def add(s: dict) -> None:
        item = s.get("item_id") if s else None
        if isinstance(item, int):
            number.setdefault(item, len(out) + 1)
        out.append(_source_row(s, len(out) + 1, tz))

    if answer.get("agent"):
        cited = [x for x in answer.get("sources") or [] if isinstance(x, dict)]
        got = {s.get("item_id"): s for s in table.sources(store, cited, limit=None)}
        for ref in cited:                  # in their order, each at its number: [3] is the third
            add(got.get(ref.get("item_id")) or {})
    refs: list[dict] = []
    for part in answer.get("parts") or []:
        if isinstance(part, dict):
            refs += [x for x in part.get("src") or [] if isinstance(x, dict)]
    if with_rows:
        for r in rows:
            for cell in (r.get("cells") or {}).values():
                if isinstance(cell, dict):
                    refs += [x for x in cell.get("src") or [] if isinstance(x, dict)]
    for s in table.sources(store, refs, limit=None) if refs else []:
        item = s.get("item_id")
        if isinstance(item, int) and item not in number:
            add(s)
    return out, number


def _extra(store: AskStore, v: int) -> list[Table]:
    """The chat's other tabs of a table read from the emails, when they hold rows: Needs a look, Outside the
    dates."""
    if _agent(store) or _directory(store):
        return []
    out = []
    review = table.materialize(store, v, "review", limit=ALL)["rows"]
    if review:
        rows = [[str(e.get("about") or ""), table.field_label(e["field"]) if e.get("field") else "",
                 _days_in(str(e.get("value") or "")), _days_in(_why(e.get("why")))] for e in review]
        out.append(_make_table(["About", "Field", "Value", "Why"], rows, title="Needs a look", own=False))
    outside = table.materialize(store, v, "outside", limit=ALL)
    if outside["rows"]:
        out.append(_grid_table(outside["columns"], outside["rows"], own=False, title="Outside the dates",
                               reason=True))
    return out


def document(store: AskStore, v: int, *, limit: int | None = None) -> Doc:
    """What every file of version v holds, in the chat's order. limit: the most rows of the answer's own table
    (a PDF or Word file); a line under it says how many more the other files hold."""
    title = str(store.get("shown") or store.get("request") or "Answer").strip() or "Answer"
    answer = _answer(store)
    page = table.materialize(store, v, "answer", limit=ALL if limit is None else limit)
    agent = bool(answer.get("agent"))
    main = None
    if (not agent or answer.get("table") or answer.get("listed")) and _visible(page["columns"]) and page["rows"]:
        main = _grid_table(page["columns"], page["rows"], own=agent, main=True,
                           total=int(page.get("total") or len(page["rows"])))
    sources, number = _sources(store, answer, page["rows"], _rows_cite(store, answer))
    blocks: list = []
    placed = False
    text = str(answer.get("text") or "")
    if text and agent:
        if _own_words(store):          # never the "12 rows." line the program leads a table alone with
            split = askjob.split_at_table(answer) if main is not None else None
            if split:
                blocks = _words(split[0]) + [main] + _words(split[1])
                placed = True
            else:
                blocks = _words(text)
    elif text:
        blocks = _words(text)
        for part in answer.get("parts") or []:
            if not isinstance(part, dict) or not part.get("text"):
                continue
            ids = [s.get("item_id") for s in table.sources(store, part.get("src") or [], limit=None)]
            cites = "".join(f" [{number[i]}]" for i in dict.fromkeys(ids) if i in number)
            words = _days_in(str(part["text"])) + cites
            blocks.append(Block("• " + words, "li", marker="-", body=words, md=words))
    else:
        plan = store.plan()
        if plan is not None and plan.route == "person":
            for x in store.get("summary") or []:
                if isinstance(x, dict) and x.get("text"):
                    words = _days_in(str(x["text"]))
                    blocks.append(Block("• " + words, "li", marker="-", body=words, md=words))
    gap = not_narrowed(store, file=True)
    if gap:
        blocks.append(Block(_days_in(gap)))
    if main is not None and not placed:
        blocks.append(main)
    if main is not None and main.total > len(main.rows):
        at = blocks.index(main) + 1
        blocks.insert(at, Block(f"The first {len(main.rows):,} of {main.total:,} rows are shown here; the Excel and "
                                "CSV files have every row.", "note"))
    if text:
        # what the conversations read left out (emails of long ones, files that could not be read): the chat says
        # it in grey under the answer, and so does the file
        gone = str(answer.get("left_out") or "") or left_out_note(store)
        if gone:
            blocks.append(Block(_days_in(gone), "note"))
    if not blocks:
        empty = ("The answer was not finished when this file was made. Download it again once it is."
                 if is_partial(store) else str(store.get("empty_label") or "Nothing in the emails matched."))
        blocks.append(Block(_days_in(empty)))
    _name_tables(blocks)
    return Doc(title, blocks, sources, _extra(store, v))


def _sources_table(sources: list[dict]) -> Table:
    rows = [[str(s["n"]), _day_text(s["date"]) if s.get("date") else "", s.get("from") or "", s.get("to") or "",
             s.get("subject") or ""] for s in sources]
    return Table(list(SOURCE_COLUMNS), rows, ["sno", "date", "text", "text", "text"], "Sources", False, len(rows))


_BOLD = re.compile(r"\*\*([^*\n]+?)\*\*")


def _runs(b) -> list[tuple[str, bool]]:
    """A block's words as (text, bold) pieces: its **bold** as written."""
    md = (getattr(b, "md", "") or str(b)) if getattr(b, "kind", "p") != "h" else str(b)
    parts = _BOLD.split(md)
    return [(p.replace("**", "") if k % 2 == 0 else p, k % 2 == 1) for k, p in enumerate(parts) if p]


def _shown(value) -> str:
    return "" if value is None else str(value)


# ------------------------------------------------------------------------------------------------ Excel

def _sheet_table(sheet: xlsx.Sheet, t: Table, *, autofilter: bool, keep_header: bool = False) -> None:
    rows = [[typed(c, k) for c, k in zip(r, t.kinds, strict=False)] for r in t.rows]
    sheet.table(t.columns, rows, t.align(), muted=t.muted(), autofilter=autofilter, formats=t.formats(),
                keep_header=keep_header, name=_sheet_title(t.title) or "Table")


def _sheet_title(title: str) -> str:
    """A table's title as a sheet name: at most 31 letters, cut between words."""
    title = " ".join(str(title or "").split())
    if len(title) <= 31:
        return title
    cut = title[:32].rsplit(" ", 1)[0] if " " in title[:32] else title[:31]
    return cut.rstrip(" -–:,;") or title[:31]


def build_xlsx(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    """The workbook: Answer (the answer laid out like a document), each of its tables on a sheet of its own when it
    has two or more, Needs a look and Outside the dates when they hold rows, and Sources."""
    doc = document(store, v)
    answer = xlsx.Sheet("Answer", document=True)
    answer.title(doc.title)
    primary = doc.primary
    # an answer with one table keeps its header in view (and prints it on every page) under the words above it;
    # an answer with more has each on a sheet of its own for that
    alone = len(doc.tables) == 1
    for b in doc.blocks:
        if isinstance(b, Table):
            _sheet_table(answer, b, autofilter=b is primary, keep_header=alone)
        elif b.kind == "h":
            answer.heading(str(b), b.level)
        else:
            answer.text(_runs(b), b.kind, depth=b.depth, marker=b.marker)
    sheets = [answer]
    tables = doc.tables
    reserved = {"answer", "sources", "needs a look", "outside the dates"}
    if len(tables) >= 2:
        for k, t in enumerate(tables, 1):
            name = _sheet_title(t.title) or f"Table {k}"
            sheet = xlsx.Sheet(f"{name} (table)" if name.casefold() in reserved else name)
            _sheet_table(sheet, t, autofilter=True)
            sheets.append(sheet)
    for t in doc.extra:
        sheet = xlsx.Sheet(t.title)
        _sheet_table(sheet, t, autofilter=True)
        sheets.append(sheet)
    if doc.sources:
        sheet = xlsx.Sheet("Sources")
        _sheet_table(sheet, _sources_table(doc.sources), autofilter=True)
        sheets.append(sheet)
    return xlsx.workbook(sheets)


# ------------------------------------------------------------------------------------------------ CSV

def _plain_muted(value) -> str:
    """A value not read yet in a file with no grey: in brackets, "(Waiting for Start)", never read as a status."""
    return f"({value})"


def _uncite(text, sources: int):
    """Words without their [1] [2] (a file with no Sources list: they would point to nothing). Only the numbers
    of the answer's sources are cites; "[2024]" stays."""
    if not isinstance(text, str) or "[" not in text or not sources:
        return text

    def one(m: re.Match) -> str:
        return "" if 1 <= int(m.group(1)) <= sources else m.group(0)
    out = re.sub(r"\s*\[(\d{1,4})\](?!\()", one, text)
    return out if out.strip() or not text.strip() else text


def _csv_value(value, kind: str, sources: int = 0):
    if isinstance(value, Muted):
        return _plain_muted(value)
    x = typed(value, kind)
    if isinstance(x, date):
        return x.isoformat()
    return "" if x is None else _uncite(x, sources)


def build_csv(store: AskStore, v: int, tab: str = "answer") -> bytes:
    """One tab of version v as data (UTF-8 with BOM, CRLF): the answer's main table with its S.No (an answer with
    no table: its words, one line per paragraph or list item), or the rows of another tab."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    t: Table | None = None
    cites = 0
    if tab == "answer":
        doc = document(store, v)
        t = doc.primary
        cites = len(doc.sources)
        if t is None:
            for b in doc.blocks:
                if not isinstance(b, Table) and b.kind != "note":
                    w.writerow([csv_cell(_uncite(_text_line(b), cites))])
    elif tab == "outside":
        page = table.materialize(store, v, "outside", limit=ALL)
        t = _grid_table(page["columns"], page["rows"], own=False, reason=True)
    elif tab == "review":
        rows = [[str(e.get("about") or ""), table.field_label(e["field"]) if e.get("field") else "",
                 str(e.get("value") or ""), str(e.get("why") or "")]
                for e in table.materialize(store, v, "review", limit=ALL)["rows"]]
        t = _make_table(["About", "Field", "Value", "Why"], rows, own=False, kinds=["text"] * 4)
    else:
        rows = [[str(u.get("title") or ""), str(u.get("first_date") or ""), str(u.get("last_date") or ""),
                 str(u.get("reason") or "")] for u in table.unread_rows(store)]
        t = _make_table(["Title", "First date", "Last date", "Why"], rows, own=False)
    if t is not None:
        w.writerow([csv_cell(x) for x in t.columns])
        for r in t.rows:
            w.writerow([csv_cell(_csv_value(c, k, cites)) for c, k in zip(r, t.kinds, strict=False)])
    return ("﻿" + buf.getvalue()).encode("utf-8")


# ------------------------------------------------------------------------------------------------ PDF and Word

# a date standing alone; a web, mailto or www address, a share path, an email address or a file name holding a
# date ("Timesheet-2023-10-02.xlsx") is matched whole and kept as written, the same rule as the chat's
_ISO_DAY = re.compile(r"(?:https?://|mailto:|www\.|\\\\)[^\s<>\"]+|[\w.%+-]+@[\w-]+(?:\.[\w-]+)+"
                      r"|[^\s<>\"'()\[\]]*\d{4}-\d{2}-\d{2}[^\s<>\"'()\[\]]*?\.[A-Za-z][A-Za-z0-9]{0,5}(?![A-Za-z0-9])"
                      r"|(\d{4})-(\d{2})-(\d{2})", re.I)
_DAY_BEFORE = re.compile(r"[\w/=&?#@~+\\.-]")
_DAY_AFTER = re.compile(r"[\w/=&?#@~+\\-]|\.[A-Za-z0-9]")


def _day_text(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _days_in(text: str) -> str:
    """ISO days in words written for people ("from 2023-10-02") as "Oct 2, 2023"."""
    text = text or ""

    def one(m):
        if m.group(1) is None:
            return m.group(0)       # an address, a path or a file name: as written
        before, after = text[m.start() - 1:m.start()], text[m.end():m.end() + 2]
        if (before and _DAY_BEFORE.fullmatch(before)) or _DAY_AFTER.match(after):
            return m.group(0)       # a piece of a code or a name ("PO-2023-10-02-7")
        try:
            return _day_text(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            return m.group(0)
    return _ISO_DAY.sub(one, text)


def _grid(t: Table) -> Grid:
    return Grid(list(t.columns), [[_shown(c) for c in r] for r in t.rows], t.align(), t.muted(), t.title)


def _paper(doc: Doc) -> list:
    """The blocks the PDF and Word writers lay out: the words, every table, then Sources as a table."""
    out: list = []
    for b in doc.blocks:
        if isinstance(b, Table):
            out.append(_grid(b))
        else:
            out.append(Para(_runs(b), b.kind, level=b.level, depth=b.depth, marker=b.marker))
    if doc.sources:
        out.append(Para([("Sources", True)], "h", level=2))
        out.append(_grid(_sources_table(doc.sources[:MAX_DOC_SOURCES])))
        more = len(doc.sources) - MAX_DOC_SOURCES
        if more > 0:
            out.append(Para([(f"{more:,} more source emails are listed in the Excel file's Sources sheet.", False)],
                            "note"))
    return out


def build_pdf(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    doc = document(store, v, limit=MAX_DOC_ROWS)
    return pdfdoc.render(doc.title, _paper(doc))


def build_docx(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    doc = document(store, v, limit=MAX_DOC_ROWS)
    return docxdoc.render(doc.title, _paper(doc))


# ------------------------------------------------------------------------------------------------ Markdown

_MD_PUNCT = re.escape("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_MD_LINK_BRACKETS = re.compile(r"\[([^\[\]\n]*)\](?=\()")            # "[x](…)", "![x](…)": a link or a picture
_MD_LINK_DEFINITION = re.compile(r"^(\s{0,3})\[([^\[\]\n]+)\]:")        # "[1]: https://…" would make [1] a link
_MD_TAG = re.compile(r"<(?=[A-Za-z/!?])(?![^<>\s@]+@[^<>\s@]+\.[^<>\s@]+>)")  # "<img …>"; never "<rhea@x.test>"
_MD_LINE_MARK = re.compile(r"^(\s*)(?:(\d{1,9})(?=[.)](?:\s|$))|(?=[#>+](?:\s|$)|[-*](?:\s|$)|#{1,6}\s))")


def _md_escape(text: str, *, cell: bool = False) -> str:
    """Text from the mailbox as plain Markdown text, escaped only where a Markdown program would read it as
    something else: a link or a picture ("[x](javascript:...)", "![x](…)"), HTML ("<img onerror=...>"), code,
    stars that would make it italic, and in a table cell a "|". What reads the same either way stays as written, so
    the file reads cleanly in Notepad too: a cite "[1]", an address "<rhea@bluepeak.test>", "C:\\Users"."""
    t = re.sub(rf"\\(?=[{_MD_PUNCT}])", r"\\\\", str(text))               # a backslash that would escape
    t = _MD_LINK_BRACKETS.sub(r"\\[\1\\]", t)
    t = _MD_TAG.sub(r"\\<", t)
    if t.count("`") >= 2:
        t = t.replace("`", "\\`")
    if t.count("*") >= 2:
        t = t.replace("*", "\\*")
    t = t.replace("~~", "\\~\\~")
    if cell:
        t = t.replace("|", "\\|")
    return t


def _md_line(text: str) -> str:
    """A line of words that must not start a list, a heading or a quote ("2024. was busy", "# 3 open roles")."""
    text = _MD_LINK_DEFINITION.sub(r"\1\\[\2\\]:", text)
    m = _MD_LINE_MARK.match(text)
    if not m:
        return text
    if m.group(2):
        return text[:m.end(2)] + "\\" + text[m.end(2):]
    return text[:m.end(1)] + "\\" + text[m.end(1):]


def _md_cell(value, *, escape_md: bool = True) -> str:
    """A table cell (or a title) as one line of Markdown: never a link, a picture or HTML in the program that opens
    it ("<img onerror=...>", "[x](javascript:...)" stay text); a "|" in it never ends the cell. A value not read
    yet in italics, as the chat shows it in grey."""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not escape_md:
        out = text.replace("|", "\\|")
    else:
        out = _md_escape(text, cell=True)
    return f"*{out}*" if isinstance(value, Muted) and out else out


def _md_table(t: Table, *, escape_md: bool = True) -> list[str]:
    rule = {"sno": ":---:", "number": "---:"}

    def cell(x) -> str:
        line = _one_line(x)
        return _md_cell(Muted(line) if isinstance(x, Muted) else line, escape_md=escape_md) or " "
    return (["| " + " | ".join(_md_cell(c, escape_md=escape_md) for c in t.columns) + " |",
             "|" + "|".join(rule.get(k, "---") for k in t.kinds) + "|"] +
            ["| " + " | ".join(cell(x) for x in row) + " |" for row in t.rows])


def _md_words(text: str, *, escape_md: bool = True) -> str:
    """Words of the answer as Markdown, its **bold** kept bold; escaped only where needed (_md_escape)."""
    out = []
    for k, part in enumerate(re.split(r"\*\*([^*\n]+?)\*\*", str(text))):
        esc = re.sub(r"[ \t]+", " ", part)
        esc = _md_escape(esc) if escape_md else esc
        out.append(f"**{esc.strip()}**" if k % 2 and esc.strip() else esc)
    words = "".join(out).strip()
    return _md_line(words) if escape_md else words


_ORDERED = re.compile(r"\d+[.)]")


def _list_goes_on(blocks: list, k: int) -> bool:
    """Is block k a list item followed by an item of the same list (a "- " list then a "1. " list are two)?"""
    b = blocks[k]
    nxt = blocks[k + 1] if k + 1 < len(blocks) else None
    if not (isinstance(b, Block) and b.kind == "li" and isinstance(nxt, Block) and nxt.kind == "li"):
        return False
    if nxt.depth:
        return True
    top = next((x for x in reversed(blocks[:k + 1]) if isinstance(x, Block) and x.kind == "li" and not x.depth), b)
    return bool(_ORDERED.fullmatch(top.marker or "")) == bool(_ORDERED.fullmatch(nxt.marker or ""))


def _md_blocks(blocks: list, *, escape_md: bool = True) -> list[str]:
    """The answer's blocks as Markdown, in the shape it was written: "## " headings, "- " and "1. " items (an item
    under another indented under it, one list with no blank line between its items), "> " quotes, tables.
    escape_md=False: the words as written (the JSON file's answer, read by programs, not a Markdown viewer)."""
    out: list[str] = []
    e = escape_md

    def words(x: str) -> str:
        return _md_words(x, escape_md=e)

    for n, b in enumerate(blocks):
        if isinstance(b, Table):
            out += _md_table(b, escape_md=e) + [""]
            continue
        kind = b.kind
        if kind == "h":
            out += ["#" * min(4, max(2, b.level)) + " " + words(str(b)), ""]
        elif kind == "li":
            pad = "   " * b.depth
            first, *rest = b.md.split("\n")
            out += [f"{pad}{b.marker or '-'} {words(first)}" + ("  " if rest else "")]
            out += [f"{pad}   {words(x)}" + ("  " if k < len(rest) - 1 else "") for k, x in enumerate(rest)]
            if not _list_goes_on(blocks, n):
                out.append("")
        elif kind == "quote":
            out += [f"> {words(x)}  " for x in b.md.split("\n")] + [""]
        elif kind == "note":
            out += [f"*{_md_cell(str(b), escape_md=e)}*", ""]
        else:
            out += ["  \n".join(words(x) for x in (b.md or str(b)).split("\n")), ""]
    return out


def build_md(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    """Markdown: the question as the heading, the answer as it was written (its headings, lists, quotes and bold,
    every table where it stands, each with its S.No), then the Sources as a table."""
    doc = document(store, v)
    out = [f"# {_md_cell(doc.title)}", ""] + _md_blocks(doc.blocks)
    if doc.sources:
        out += ["## Sources", ""] + _md_table(_sources_table(doc.sources)) + [""]
    return ("\n".join(out).rstrip() + "\n").encode("utf-8")


# ------------------------------------------------------------------------------------------------ plain text

TXT_WIDTH = 110               # the widest a table's line gets: it fits a printed page and Notepad, never wraps there
TXT_COL = 50                  # the widest a column of a plain-text table gets; longer values wrap
TXT_GAP = "   "
TXT_MIN_COL = 14              # a column of words is never squeezed narrower than this (or its longest word)
TXT_MAX_LINES = 3             # a table whose values would wrap over more lines than this is laid out as records


def _txt_cell(value) -> str:
    return _plain_muted(value) if isinstance(value, Muted) and str(value) else _shown(value)


def _wrap_txt(text: str, width: int) -> list[str]:
    return [ln for para in str(text).split("\n")
            for ln in (textwrap.wrap(para, width, break_on_hyphens=False) or [""])]


def _txt_widths(t: Table, cells: list[list[str]]) -> list[int] | None:
    """The columns' widths, the whole line at most TXT_WIDTH: each as wide as its longest value (at most TXT_COL);
    when that is too wide, the widest columns are narrowed alike, never under their longest word (or TXT_MIN_COL).
    None: the table is too wide for that (it is laid out as records)."""
    natural, floor = [], []
    for i, head in enumerate(t.columns):
        lines = [ln for r in cells for ln in (r[i].split("\n") if i < len(r) else [""])]
        nat = max(len(head), min(TXT_COL, max([len(x) for x in lines] + [0])))
        word = max([len(w) for x in lines for w in x.split()] + [len(w) for w in head.split()] + [1])
        natural.append(nat)
        floor.append(nat if t.kinds[i] in ("sno", "number", "date") else min(nat, max(TXT_MIN_COL, min(word, 30))))
    room = TXT_WIDTH - len(TXT_GAP) * (len(natural) - 1)
    if sum(natural) <= room:
        return natural
    if sum(floor) > room:
        return None
    level = max(natural)
    while level > 1 and sum(max(f, min(n, level)) for f, n in zip(floor, natural, strict=True)) > room:
        level -= 1
    widths = [max(f, min(n, level)) for f, n in zip(floor, natural, strict=True)]
    tall = [max(len(_wrap_txt(r[i], w)) for i, w in enumerate(widths)) for r in cells]
    if tall and (max(tall) > TXT_MAX_LINES or sum(tall) > 1.8 * len(tall)):
        return None
    return widths


def _txt_table(t: Table, widths: list[int] | None = None, spaced: bool = False) -> list[str]:
    """A table in aligned columns, three spaces apart, its header underlined; a value too long for its column
    wraps (spaced: a blank line between rows, so wrapped rows stay apart). widths None: as records."""
    cells = [[_txt_cell(c) for c in r] for r in t.rows]
    if widths is None:
        return _txt_records(t, cells)
    right = [k in ("sno", "number") for k in t.kinds]

    def lines_of(row: list[str]) -> list[str]:
        cols = [_wrap_txt(row[i] if i < len(row) else "", w) for i, w in enumerate(widths)]
        out = []
        for k in range(max(len(c) for c in cols)):
            pieces = []
            for i, w in enumerate(widths):
                x = cols[i][k] if k < len(cols[i]) else ""
                pieces.append(x.rjust(w) if right[i] else x.ljust(w))
            out.append(TXT_GAP.join(pieces).rstrip())
        return out

    out = lines_of(list(t.columns)) + [TXT_GAP.join("-" * w for w in widths)]
    for k, r in enumerate(cells):
        if spaced and k:
            out.append("")
        out += lines_of(r)
    return out


def _txt_records(t: Table, cells: list[list[str]]) -> list[str]:
    """A table too wide for a line as one block per row: each column's name, then its value (a long one wraps under
    itself); S.No first; a blank value left out; a blank line between rows."""
    label = min(24, max(len(c) for c in t.columns))
    room = max(30, TXT_WIDTH - label - len(TXT_GAP))
    out: list[str] = []
    for k, row in enumerate(cells):
        if k:
            out.append("")
        for head, value in zip(t.columns, row, strict=False):
            if not value and head != SNO:
                continue
            names = _wrap_txt(head, label)
            values = _wrap_txt(value, room)
            for n in range(max(len(names), len(values))):
                name = names[n] if n < len(names) else ""
                val = values[n] if n < len(values) else ""
                out.append((name.ljust(label) + TXT_GAP + val).rstrip())
    return out


def _txt_layout(t: Table) -> tuple[list[int] | None, bool]:
    """A table's column widths (None: records) and whether any of its rows wraps."""
    cells = [[_txt_cell(c) for c in r] for r in t.rows]
    widths = _txt_widths(t, cells)
    wraps = widths is not None and any(len(_wrap_txt(r[i], w)) > 1 for r in cells for i, w in enumerate(widths))
    return widths, wraps


def _underlined(text: str, mark: str) -> list[str]:
    """A title or heading, wrapped at TXT_WIDTH, underlined as long as its longest line."""
    lines = _wrap_txt(text, TXT_WIDTH)
    return lines + [mark * max(3, max(len(x) for x in lines))]


def _txt_block(b) -> list[str]:
    """A block of the answer as lines of the plain-text file: a heading underlined, an item indented as deep as it
    is, a quote with "> "."""
    if getattr(b, "kind", "") == "h":
        return _underlined(str(b), "-")
    return _text_line(b).split("\n")


def build_txt(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    """A plain-text copy: the question, the answer's words, every table in aligned columns where it stands (a table
    too wide for a 110-character line as one block per row), then the Sources; a blank line between blocks. Rows
    are set apart by a blank line in every table of the file when any of them wraps. Opens in any program; nothing
    is cut."""
    doc = document(store, v)
    sources = _sources_table(doc.sources) if doc.sources else None
    layouts = {id(t): _txt_layout(t) for t in doc.tables + ([sources] if sources else [])}
    spaced = any(w for _, w in layouts.values())
    out = _underlined(doc.title, "=") + [""]
    blocks = doc.blocks
    for k, b in enumerate(blocks):
        if isinstance(b, Table):
            out += _txt_table(b, layouts[id(b)][0], spaced) + [""]
            continue
        out += _txt_block(b)
        if not _list_goes_on(blocks, k):
            out.append("")
    if sources:
        out += _underlined("Sources", "-") + [""] + _txt_table(sources, layouts[id(sources)][0], spaced)
    return ("\r\n".join(x.replace("\r", "").replace("\n", "\r\n") for x in out).rstrip() + "\r\n").encode("utf-8")


# ------------------------------------------------------------------------------------------------ JSON

def _json_value(value, kind: str):
    if isinstance(value, Muted):
        return _plain_muted(value) if str(value) else ""
    x = typed(value, kind)
    if isinstance(x, date):
        return x.isoformat()
    return "" if x is None else x


def build_json(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    """The answer as data: the question, its words as Markdown (its tables where they stand), every table (title,
    columns, rows; dates as YYYY-MM-DD, numbers as numbers) and the Sources."""
    doc = document(store, v)
    data = {"question": doc.title,
            "answer": "\n".join(_md_blocks(doc.blocks, escape_md=False)).strip(),
            "tables": [{"title": t.title, "columns": list(t.columns),
                        "rows": [[_json_value(c, k) for c, k in zip(r, t.kinds, strict=False)] for r in t.rows]}
                       for t in doc.tables],
            "sources": [{"n": s["n"], "date": s["date"].isoformat() if s.get("date") else "", "from": s["from"],
                         "to": s["to"], "subject": s["subject"]} for s in doc.sources]}
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


# ------------------------------------------------------------------------------------------------ web page

_HTML_CSS = ("body{font:15px/1.55 -apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1c232e;"
             "margin:0;padding:40px 48px;background:#fff}"
             "main{max-width:1200px}h1,p,h2,h3,h4,ul,ol,blockquote{max-width:900px}"
             "h1{font-size:24px;line-height:1.3;margin:0 0 22px;padding-bottom:12px;border-bottom:1px solid #d5dbe1}"
             "h2{font-size:18px;margin:28px 0 10px}h3,h4{font-size:16px;margin:24px 0 8px}"
             "p{margin:0 0 12px}ul,ol{margin:0 0 14px;padding-left:28px}li{margin:5px 0}"
             "blockquote{margin:12px 0;padding:4px 16px;border-left:3px solid #c5cdd6;color:#5d6572;font-style:italic}"
             "p.note{color:#6b7582;font-size:13px;font-style:italic}"
             # a wide table scrolls sideways in its own box: the page never cuts a column off
             ".wrap{overflow-x:auto;margin:16px 0 20px}"
             "table{border-collapse:collapse;font-size:13.5px;line-height:1.45}"
             "th,td{border:1px solid #c5cdd6;padding:6px 12px;text-align:left;vertical-align:top}"
             "th{background:#e7edf4;font-weight:600}td{max-width:28em;overflow-wrap:break-word}"
             "tbody tr:nth-child(even) td{background:#f7f9fb}"
             "th.c,td.c{text-align:center;white-space:nowrap}th.n,td.n{text-align:right;white-space:nowrap}"
             "td.s{white-space:nowrap}td.m{color:#6b7582;font-style:italic}"
             # printed: every column on the paper, the header again on each page, no row cut in two
             "@page{margin:0.6in}"
             "@media print{body{padding:0;font-size:12px}main,h1,p,h2,h3,h4,ul,ol,blockquote{max-width:none}"
             ".wrap{overflow:visible}table{font-size:11px;width:auto;max-width:100%}th,td{padding:4px 8px}"
             "td{max-width:none}"
             "thead{display:table-header-group}tr{break-inside:avoid}"
             "h2,h3,h4{break-after:avoid}}")
_HTML_WIDE = "@page{size:letter landscape}"   # added when a table has more columns than fit across portrait paper


def _td(text: str, kind: str = "text", muted: bool = False) -> str:
    """A table cell: S.No centred, a number to the right, a short value ("(908) 555-0157", "Jun 17, 2024") never
    broken over lines, a value not read yet in grey; two values in one cell on two lines."""
    cls = " ".join(c for c in ("c" if kind == "sno" else "n" if kind == "number" else
                               "s" if len(text) <= pdfdoc.SHORT_CELL else "", "m" if muted else "") if c)
    body = "<br>".join(escape(x) for x in str(text).split("\n"))
    return f'<td class="{cls}">{body}</td>' if cls else f"<td>{body}</td>"


def _html_table(t: Table) -> list[str]:
    head = "".join(f'<th class="{"c" if k == "sno" else "n" if k == "number" else ""}">{escape(c)}</th>'
                   .replace(' class=""', "") for c, k in zip(t.columns, t.kinds, strict=False))
    rows = ["<tr>" + "".join(_td(_shown(x), k, isinstance(x, Muted)) for x, k in zip(r, t.kinds, strict=False))
            + "</tr>" for r in t.rows]
    return [f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>', *rows, "</tbody></table></div>"]


def _html_words(text: str) -> str:
    """Words of the answer for the web page: escaped, **bold** as bold, a line break as <br>."""
    parts = re.split(r"\*\*([^*\n]+?)\*\*", str(text))
    return "".join(f"<strong>{escape(x)}</strong>" if k % 2 else escape(x) for k, x in enumerate(parts)) \
        .replace("\n", "<br>")


def _html_blocks(blocks: list) -> list[str]:
    """The answer's blocks as the web page shows them, in the shape it was written: headings, lists (an item under
    another nested in it, numbers as written), quotes, tables, bold."""
    out: list[str] = []
    open_: list[tuple[str, int]] = []         # the lists open: (tag, depth), outermost first

    def close(depth: int) -> None:
        while open_ and open_[-1][1] >= depth:
            out.append(f"</li></{open_.pop()[0]}>")

    for b in blocks:
        kind = "table" if isinstance(b, Table) else b.kind
        if kind != "li":
            close(0)
        if kind == "table":
            out.extend(_html_table(b))
        elif kind == "h":
            n = min(4, max(2, b.level))
            out.append(f"<h{n}>{escape(str(b))}</h{n}>")
        elif kind == "li":
            tag = "ul" if b.marker == "-" else "ol"
            close(b.depth + 1)
            if open_ and open_[-1][1] == b.depth and open_[-1][0] != tag:
                close(b.depth)
            if open_ and open_[-1][1] == b.depth:
                out.append("</li>")
            else:
                start = re.match(r"\d+", b.marker or "")
                attr = f' start="{int(start.group(0))}"' if tag == "ol" and start and int(start.group(0)) != 1 else ""
                out.append(f"<{tag}{attr}>")
                open_.append((tag, b.depth))
            out.append(f"<li>{_html_words(b.md)}")
        elif kind == "quote":
            out.append(f"<blockquote><p>{_html_words(b.md or str(b))}</p></blockquote>")
        elif kind == "note":
            out.append(f'<p class="note">{escape(str(b))}</p>')
        else:
            out.append(f"<p>{_html_words(b.md or str(b))}</p>")
    close(0)
    return out


def build_html(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    """A web page of the answer that opens in any browser, offline: no scripts, no outside files."""
    doc = document(store, v)
    wide = _HTML_WIDE if any(len(t.columns) > pdfdoc.PORTRAIT_MAX_COLUMNS for t in doc.tables) else ""
    parts = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">",
             f"<title>{escape(doc.title)}</title><style>{_HTML_CSS}{wide}</style></head><body><main>",
             f"<h1>{escape(doc.title)}</h1>"]
    parts += _html_blocks(doc.blocks)
    if doc.sources:
        parts += ["<h2>Sources</h2>"] + _html_table(_sources_table(doc.sources))
    parts.append("</main></body></html>")
    return "\n".join(parts).encode("utf-8")


BUILDERS = {"json": build_json, "txt": build_txt, "md": build_md, "html": build_html}
