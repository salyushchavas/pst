"""The emails closest to a search that no email matches whole.

The search box finds the emails that hold every word and pass every filter. One part that is written another way, or
stands in another place, and it finds nothing, though the email is there. Over 300 questions on public mailboxes that
was one first search in four, and mostly for one reason: from:"dana whitfield" is who sent the email, and her words are
often in a reply or a forward somebody else sent.

So each part of the query is looked for by itself, as asked first, then where and how else it may be written:
  - a person or word asked for in one place (from:, to:, subject:) anywhere in the email;
  - the words of a phrase, not side by side;
  - in the text of a file attached to the email;
  - another form of the word this mailbox uses ("paid": payment, pay), or, for a word it never writes, the nearest
    spelling it does.
The emails are ordered by how much of the query they hold, a rare part weighing more than a common one, and each says
what it lacks. They are never counted as matches. No AI, no word lists of any business: the words are the mailbox's own."""
from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field

from . import search
from .textutil import fold

MAX_PARTS = 8           # parts of a query looked at
POOL = 300              # emails weighed, the best of each way to look
PER_THREAD = 3          # emails of one conversation shown
MAX_FORMS = 6           # other forms of one word
# how much a part counts by how it was found
AS_ASKED, IN_FILE, ELSEWHERE, OTHER_FORM, APART = 1.0, 0.9, 0.85, 0.7, 0.5

# English verbs whose forms share no stem: any office writes "paid" for what another writes "payment"
_IRREGULAR = {
    "paid": "pay", "sent": "send", "bought": "buy", "sold": "sell", "told": "tell", "met": "meet", "made": "make",
    "held": "hold", "kept": "keep", "began": "begin", "begun": "begin", "gave": "give", "given": "give", "took": "take",
    "taken": "take", "wrote": "write", "written": "write", "spoke": "speak", "spoken": "speak", "went": "go",
    "gone": "go", "came": "come", "found": "find", "lost": "lose", "won": "win", "built": "build", "spent": "spend",
    "lent": "lend", "chose": "choose", "chosen": "choose", "broke": "break", "broken": "break", "said": "say",
    "thought": "think", "brought": "bring", "taught": "teach", "caught": "catch", "grew": "grow", "grown": "grow",
    "knew": "know", "known": "know", "withdrew": "withdraw", "withdrawn": "withdraw", "ran": "run", "rose": "rise",
    "risen": "rise", "fell": "fall", "fallen": "fall", "led": "lead", "left": "leave", "drove": "drive",
    "driven": "drive", "flew": "fly", "flown": "fly", "forgot": "forget", "forgotten": "forget", "understood": "understand",
    "children": "child", "people": "person", "men": "man", "women": "woman"}
_BASES: dict[str, list[str]] = {}
for _form, _base in _IRREGULAR.items():
    _BASES.setdefault(_base, []).append(_form)
_NOUNS = ("ment", "ments", "able")          # pay: payment, payments, payable (a stemmer keeps a short word's ending)


@dataclass
class Part:
    said: str                                                   # as the query writes it
    ways: list[tuple[float, str, str]] = field(default_factory=list)    # (worth, how it is said, FTS expression)
    files: str = ""                                             # the same for the text of attached files
    sql: tuple[str, list] | None = None                         # a filter (a date, has:attachment) instead of words
    weight: float = 0.0
    n: int = 0              # emails that hold it one way or another

    def match(self) -> str:
        return " OR ".join(f"({w})" for _worth, _how, w in self.ways)


@dataclass
class Found:
    id: int
    score: float
    lacks: list[str]
    but: list[str]          # parts found another way than asked: 'dana whitfield: in the text'


def _quoted(text: str, star: bool = False) -> str:
    return '"' + text.replace('"', '""') + '"' + ("*" if star else "")


def tokens(text: str) -> list[str]:
    """The words the index splits a text into, without accents, as it keeps them."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return [w for w in re.split(r"[^\w]+|_", plain) if w]


def like(word: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", word) + "%"


def holds(conn: sqlite3.Connection, column: str) -> str:
    """The SQL condition "this column holds the word", for two arguments (holds_args). SQLite's own LIKE knows no accents ("Jose" is not in
    "José"), and a full reading of every row in Python is slow: only the few that hold a letter outside a-z are folded."""
    try:
        conn.execute("SELECT pstv_fold('')").fetchone()
    except sqlite3.OperationalError:
        last = ("", "")                 # one row is asked about for each word of a search: folded once

        def folded(s) -> str:
            nonlocal last
            s, had = str(s or ""), last
            if s != had[0]:
                last = had = (s, fold(s))
            return had[1]
        conn.create_function("pstv_fold", 1, folded, deterministic=True)
    return (f"({column} LIKE ? ESCAPE '\\' OR (length({column}) <> length(CAST({column} AS BLOB)) "
            f"AND instr(pstv_fold({column}), ?) > 0))")


def holds_args(word: str) -> tuple[str, str]:
    return like(word), fold(word)


class Words:
    """The words this mailbox writes (its search index's own list), read where they are needed."""

    def __init__(self, conn: sqlite3.Connection, has_index: bool = False):
        self.conn = conn
        self.has_index = has_index
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.mail_words USING fts5vocab('main', 'fts', 'row')")
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.word_stems USING fts5(w, tokenize='porter unicode61')")

    def between(self, low: str, high: str) -> list[tuple[str, int]]:
        return [(str(t), int(n)) for t, n in self.conn.execute(
            "SELECT term, doc FROM temp.mail_words WHERE term >= ? AND term < ?", (low, high))]

    def starting(self, start: str) -> list[tuple[str, int]]:
        return self.between(start, start + "\U0010ffff")

    def forms(self, word: str) -> list[str]:
        """Other forms of `word` this mailbox writes, the most used first ("paid": payment, pay, payments)."""
        w = word.lower()
        if len(w) < 3 or not w.isalpha():
            return []
        base = _IRREGULAR.get(w, w)
        wanted = {base, *_BASES.get(base, ())}
        out: dict[str, int] = {}
        for root in {w, base}:
            near = dict(self.starting(root[:3])) if len(root) >= 4 else \
                {t: n for t, n in self.starting(root) if len(t) <= len(root) + 5}
            self.conn.execute("DELETE FROM temp.word_stems")
            self.conn.executemany("INSERT INTO temp.word_stems(w) VALUES(?)", [(t,) for t in near if t.isalpha()])
            for (t,) in self.conn.execute("SELECT w FROM temp.word_stems WHERE word_stems MATCH ?", (_quoted(root),)):
                out[t] = near[t]
            for t in near:
                if t.startswith(root) and t[len(root):] in _NOUNS:
                    out[t] = near[t]
        for t in wanted - set(out):
            n = dict(self.between(t, t + "\0")).get(t)
            if n:
                out[t] = n
        # what the word finds itself (it also matches the longer words it starts) is no other form
        return [t for t, _n in sorted(out.items(), key=lambda x: (-x[1], x[0])) if not t.startswith(w)][:MAX_FORMS]

    def spelled(self, word: str) -> list[str]:
        """The words nearest in spelling, for a word this mailbox never writes: one letter apart, two for a long
        word, the first letter the same."""
        w = word.lower()
        if len(w) < 4 or not w.isalpha() or self.starting(w):
            return []
        most = 2 if len(w) >= 7 else 1
        near = []
        known = dict(self.starting(w[0]))
        if self.has_index:              # a company that stands only in a spreadsheet or a PDF
            self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.file_words USING fts5vocab('ix', 'fts_att', 'row')")
            for t, n in self.conn.execute("SELECT term, doc FROM temp.file_words WHERE term >= ? AND term < ?", (w[0], w[0] + "\U0010ffff")):
                known[str(t)] = known.get(str(t), 0) + int(n)
        for t, n in known.items():
            if abs(len(t) - len(w)) <= most and t.isalpha():
                d = _apart(w, t, most)
                if d <= most:
                    near.append((d, -n, t))
        if not near:
            return []
        near.sort()
        return [t for d, _n, t in near if d == near[0][0]][:3]


def nowhere(conn: sqlite3.Connection, words: list[str], has_index: bool = False) -> list[str]:
    """Of these words, those this mailbox writes nowhere, not even inside a longer word: no email, name, address, file name,
    text of a file or row of a spreadsheet. A search that finds nothing says only that; without this the AI looked for a
    person who does not exist in 22 requests, reading every table."""
    out = []
    Words(conn, has_index)              # makes the emails' word list it reads
    looks = [("SELECT 1 FROM fts WHERE fts MATCH ? LIMIT 1", True)]
    if has_index:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.file_words USING fts5vocab('ix', 'fts_att', 'row')")
        looks.append(("SELECT 1 FROM ix.fts_att WHERE fts_att MATCH ? LIMIT 1", True))
    looks += [(f"SELECT 1 FROM temp.{vocab} WHERE {holds(conn, 'term')} LIMIT 1", False)
              for vocab in ("mail_words", "file_words")[:2 if has_index else 1]]
    for w in list(dict.fromkeys(t.lower() for x in words for t in tokens(x)))[:MAX_PARTS]:
        if len(w) < 3 or w.isdigit():
            continue
        if not any(conn.execute(sql, (_quoted(w, star=True),) if whole else holds_args(w)).fetchone() for sql, whole in looks):
            out.append(w)
    if out and has_index:               # hidden sheets and rows past a file's text stand in the tables only: one reading for all words
        each = ", ".join([f"MAX({holds(conn, 'cells')})"] * len(out))
        try:
            got = conn.execute(f"SELECT {each} FROM ix.sheet_rows", [a for w in out for a in holds_args(w)]).fetchone()
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e):
                raise
            got = [0] * len(out)        # an index of before the spreadsheet tables
        out = [w for w, n in zip(out, got) if not n]
    return out


_IN_SUBJECT = re.compile(r'(-)?(?:([a-z]+):)?(?:"([^"]*)"|(\S+))', re.I)
_SMALL = frozenset("about after again also and any are been being but can come could did does for from had has have her him his how "
                   "into its just may more most not now off only our out over regarding same she should some than that the their them "
                   "then there these they this those under until update was were what when where which who will with would you "
                   "your".split())
# the words a sentence is held together by, which a search query seldom has: "is the lease of the flat signed" is about a lease, a flat and signing
_GRAMMAR = frozenset("a am an and as at be by do go he i if in is it me my no of ok on or so to up us we yes".split())


def subject_match(conn: sqlite3.Connection, query: str) -> str:
    """The FTS expression of a query's words in a subject line, each in any form this mailbox writes ("Overdue invoices
    of": overdue, with invoice or invoices); "" for one that asks for no words, or only one common to everything."""
    words, ways = None, []
    group: list[str] = []
    for m in _IN_SUBJECT.finditer(query):
        no, place, said = m.group(1), (m.group(2) or "").lower(), m.group(3) if m.group(3) is not None else m.group(4)
        if said == "OR" and m.group(3) is None:
            ways.append(group)
            group = []
            continue
        if no or place not in ("", "subject"):
            continue
        for w in tokens(said):
            if len(w) < 4 or not w.isalpha() or w.lower() in _SMALL:
                continue
            words = words or Words(conn)
            group.append("(" + " OR ".join([_quoted(w.lower(), star=True)] + [_quoted(f) for f in words.forms(w)]) + ")")
    ways = [" AND ".join(g) for g in (*ways, group) if len(g) > 1]
    return "subject : (" + " OR ".join(f"({w})" for w in ways) + ")" if ways else ""


def _apart(a: str, b: str, most: int) -> int:
    """Letters added, left out, changed or swapped between two words; more than `most` is not measured."""
    before: list[int] = []
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        new = [i]
        for j, y in enumerate(b, 1):
            v = min(row[j] + 1, new[j - 1] + 1, row[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                v = min(v, before[j - 2] + 1)
            new.append(v)
        if min(new) > most:
            return most + 1
        before, row = row, new
    return row[-1]


def word_part(said: str, options: list[tuple[str, bool, str]], words: Words) -> Part | None:
    """One part of a query: its options (what it says OR another way), each (text, quoted, the column a field asks
    for, "" for anywhere)."""
    part = Part(said)
    files: list[str] = []
    for text, quoted, col in options:
        toks = tokens(text)
        if not toks:
            continue
        whole = _quoted(" ".join(toks), not quoted)
        # a plural is searched as its singular too (search.singular), so that is as asked as well
        ones = search.singular(words.conn, text, has_index=words.has_index) \
            if len(toks) == 1 and not quoted and col not in ("sender_text", "recipients_text") else []
        if ones:
            whole = "(" + " OR ".join([whole, *map(_quoted, ones)]) + ")"
        part.ways.append((AS_ASKED, "", f"{{{col}}} : {whole}" if col else whole))
        if col:
            part.ways.append((ELSEWHERE, "in the text", _quoted(" ".join(toks))))
        if len(toks) > 1:
            each = " AND ".join(_quoted(t) for t in toks)
            part.ways.append((ELSEWHERE if col else APART, "in the text" if col else "not side by side", f"({each})"))
        other: list[str] = []       # each word in the forms the mailbox writes
        changed: list[str] = []
        for t in toks:
            more = words.forms(t) or words.spelled(t)
            changed += more
            other.append("(" + " OR ".join([_quoted(t), *map(_quoted, more)]) + ")")
        if changed:
            part.ways.append((OTHER_FORM, "written " + ", ".join(changed[:3]), "(" + " AND ".join(other) + ")"))
        if col not in ("sender_text", "recipients_text"):
            files.append(whole)
    if not part.ways:
        return None
    part.files = " OR ".join(files)
    return part


def sentence_parts(text: str, words: Words, most: int = MAX_PARTS) -> list[Part]:
    """A sentence as the parts of a query: each telling word by itself, in the forms the mailbox writes, the rarest first where
    there are more than find() looks at."""
    telling = (t.lower() for t in tokens(text) if t.lower() not in _GRAMMAR or len(t) > 1 and t.isupper() and not text.isupper())      # "IT", "US" are names
    parts = [p for w in dict.fromkeys(telling) if w not in _SMALL and len(w) > 1
             and (p := word_part(w, [(w, False, "")], words)) is not None]
    if len(parts) > most:
        for p in parts:
            p.n = words.conn.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH ?", (p.match(),)).fetchone()[0]
        parts = sorted((p for p in parts if p.n or p.files), key=lambda p: (p.n == 0, p.n))[:most]
    return parts


def by_words(conn: sqlite3.Connection, parts: list[Part], base: str, args: list, limit: int, leave: frozenset = frozenset()) -> list[int]:
    """The emails that hold any of the parts, by bm25: a short email about the matter before a long one that happens to hold more of its words."""
    match = " OR ".join(p.match() for p in parts if p.ways)
    if not match:
        return []
    return [i for i in _ids(conn, f"SELECT fts.rowid FROM fts JOIN items i ON i.id = fts.rowid WHERE fts MATCH ? AND {base} "
                                  "ORDER BY bm25(fts, 6.0, 4.0, 2.0, 1.0, 3.0, 2.0) LIMIT ?", [match, *args, limit + len(leave)]) if i not in leave][:limit]


def fused(lists: list[list[int]], most: int) -> list[tuple[int, list[int]]]:
    """Several ranked lists as one (reciprocal rank fusion): an email high in one, or in several, first; each with the lists it stood in."""
    score: dict[int, float] = {}
    of: dict[int, list[int]] = {}
    for k, ids in enumerate(lists):
        for rank, i in enumerate(ids):
            score[i] = score.get(i, 0.0) + 1 / (60 + rank)
            of.setdefault(i, []).append(k)
    return [(i, of[i]) for i in sorted(score, key=lambda i: (-score[i], i))[:most]]


def _ids(conn: sqlite3.Connection, sql: str, args: list) -> list[int]:
    return [int(r[0]) for r in conn.execute(sql, args)]


def find(conn: sqlite3.Connection, parts: list[Part], base: str, base_args: list, *, files: bool,
         limit: int = 10, leave: frozenset = frozenset()) -> list[Found]:
    """The emails (of those `base`, a condition on items i, keeps) that hold the most of `parts`, best first."""
    parts = parts[:MAX_PARTS]
    if not any(p.ways for p in parts):
        return []
    total = max(1, conn.execute(f"SELECT COUNT(*) FROM items i WHERE {base}", base_args).fetchone()[0])
    pool: dict[int, None] = {}
    ranked = (f"SELECT fts.rowid FROM fts JOIN items i ON i.id = fts.rowid WHERE fts MATCH ? AND {base}"
              "{more} ORDER BY bm25(fts, 6.0, 4.0, 2.0, 1.0, 3.0, 2.0) LIMIT " + str(POOL))
    filters = [p.sql for p in parts if p.sql]
    match = " OR ".join(p.match() for p in parts if p.ways)
    pool.update(dict.fromkeys(_ids(conn, ranked.replace("{more}", ""), [match, *base_args])))
    if filters:
        more = "".join(f" AND ({c})" for c, _a in filters)
        pool.update(dict.fromkeys(_ids(conn, ranked.replace("{more}", more),
                                       [match, *base_args, *(a for _c, args in filters for a in args)])))
    in_files = ("SELECT DISTINCT i.id FROM items i JOIN attachments a ON a.item_id = i.id JOIN ix.att_text t "
                f"ON t.blob = a.blob WHERE {base} AND t.rowid IN (SELECT rowid FROM ix.fts_att WHERE fts_att MATCH ?)")
    in_file: dict[int, set[int]] = {}
    for k, p in enumerate(parts):
        # a rare part's emails are all weighed, even when the emails of the common words fill the rest of the pool
        if p.ways:
            p.n = conn.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH ?", (p.match(),)).fetchone()[0]
            if p.n <= POOL:
                pool.update(dict.fromkeys(_ids(conn, "SELECT i.id FROM items i WHERE i.id IN (SELECT rowid FROM fts "
                                                     f"WHERE fts MATCH ?) AND {base}", [p.match(), *base_args])))
            if files and p.files:
                in_file[k] = set(_ids(conn, in_files, [*base_args, p.files]))
                if len(in_file[k]) <= POOL:
                    pool.update(dict.fromkeys(sorted(in_file[k])))
    wanted = [i for i in pool if i not in leave]
    if not wanted:
        return []
    among = json.dumps(wanted)
    held: dict[int, dict[int, tuple[float, str]]] = {i: {} for i in wanted}
    for k, p in enumerate(parts):
        if p.sql:
            cond, args = p.sql
            for i in _ids(conn, f"SELECT i.id FROM items i WHERE i.id IN (SELECT value FROM json_each(?)) AND ({cond})",
                          [among, *args]):
                held[i][k] = (AS_ASKED, "")
            continue
        p.weight = math.log(1 + total / (p.n + 0.5)) if p.n else 0.0
        for worth, how, expr in p.ways:
            for i in held.keys() & set(_ids(conn, "SELECT rowid FROM fts WHERE fts MATCH ?", [expr])):
                if worth > held[i].get(k, (0.0, ""))[0]:
                    held[i][k] = (worth, how)
        if files and p.files:
            for i in held.keys() & in_file[k]:
                p.weight = p.weight or math.log(1 + total)      # only files write it: as rare as a word gets
                if IN_FILE > held[i].get(k, (0.0, ""))[0]:
                    held[i][k] = (IN_FILE, "in its file")
    top = max((p.weight for p in parts), default=0.0)
    for p in parts:
        if p.sql:
            p.weight = top          # a day or a side the user set weighs as much as the rarest word
    order = {i: r for r, i in enumerate(wanted)}        # bm25's own order breaks a tie
    out = []
    for i, got in held.items():
        score = sum(parts[k].weight * worth for k, (worth, _how) in got.items())
        if score > 0 and any(parts[k].ways for k in got):
            out.append(Found(i, score, [p.said for k, p in enumerate(parts) if k not in got],
                             [f"{parts[k].said}: {how}" for k, (_w, how) in sorted(got.items()) if how]))
    out.sort(key=lambda f: (-f.score, order[f.id]))
    threads = dict(conn.execute("SELECT item_id, conv FROM ix.item_flags WHERE item_id IN (SELECT value FROM json_each(?))" if files else
                                "SELECT id, thread_key FROM items WHERE id IN (SELECT value FROM json_each(?))",
                                (json.dumps([f.id for f in out[:20 * limit]]),)).fetchall())
    shown: list[Found] = []
    of: dict[str, int] = {}
    for f in out[:20 * limit]:
        # an email that holds much less than the best one is noise, not an answer
        if len(shown) >= limit or f.score < 0.5 * out[0].score:
            break
        key = threads.get(f.id) or f"#{f.id}"
        of[key] = of.get(key, 0) + 1
        if of[key] <= PER_THREAD:       # the replies of one conversation repeat its words: a few stand for them all
            shown.append(f)
    return shown
