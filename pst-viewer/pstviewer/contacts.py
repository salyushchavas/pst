"""A person's own email address and phone number, found in the mailbox in several ways (no AI).

collect fills a record's blank email and phone with these (its ENRICH step). Each way ties a value to the person
by more than a name standing near it, so a value written about someone else is never taken for theirs:

  own_column  a spreadsheet row that names the person, in a column headed only as a contact ("Email", "Phone No.",
              "Mobile Number"): never one headed for another party ("AP Email", "Invoicing Email", "Manager Phone").
              An address there must also carry part of the person's name, unless the person is the row's first name.
  header      an email whose sender or recipient is shown with the person's full name.
  address     an address (in a header or written in an email) whose part before the @ holds two of the person's
              name words ("ravi.kumar88@…" for Ravi Kumar).
  resume      a resume attached under a file name holding two of the person's name words: the address and phone
              written at its top.
  written     an address written right after the full name, as its own: "Ravi Kumar <rk7@…>", "Ravi Kumar [mailto:rk7@…]",
              "Name: Ravi Kumar / Marketing Email id: rk7@…", in an email or a file. Another party's ("… Manager Email:")
              only when it also holds the person's name.
  spelling    any of these under the name spelled another way ("Sree Priya Nair" / "Sreepriya Nair", "Ravi Kumar" for
              Ravi Shankar Kumar), looked for only when nothing else gives one, and taken only when no other name of
              the mailbox fits that spelling, the address holds one of the person's name words, and it is a personal
              (public mail) one. The cell says the spelling.
  near        a phone written just after the person's full name in two or more emails, and never after another
              listed person's name: it only decides between values another way gives, never fills a cell alone.

Values given to two different people by the same way are dropped (a shared mailbox, an office number). The
value with the most support wins; a tie is no value (the options are kept for the cell's note). Nothing here
names a business domain: the words are those of contact columns, names and addresses."""

from __future__ import annotations

import functools
import json
import re
import sqlite3
import unicodedata
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import textutil
from .classify import is_public_domain

STRONG = ("people", "own_column", "header", "written", "resume", "address", "spelling")      # most trusted first: breaks a tie
# a phone as people write one: (202) 555-0142, 202-555-0142, 202.555.0142, +1 202 555 0142 (never an id or a date)
_PHONE = re.compile(r"(?<![\w+])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\w-])|"
                    r"(?<![\w+])\+(?!1)\d{1,3}[\s.-]\d{2,5}(?:[\s.-]\d{2,5}){1,3}(?![\w-])")
NEAR_CHARS = 300                  # how far after a full name a phone may be written to count as near it
BESIDE_CHARS = 120                # an address this close after a full name may be written as the person's own
RESUME_NAME = 160                 # characters at the very top of a resume where its own name stands
RESUME_TOP = 2_500                # characters at the top of a resume read for its address and phone
MAX_NAMES = 5_000                 # names looked up in one call (more: the rest are not looked up)
MAX_NEAR_EMAILS = 200             # emails read per name for phones near it
MAX_SPELLINGS = 6                 # ways one person's name is written that are looked for in emails
_CONTACT_WORDS = {"email", "e", "mail", "emails", "id", "address", "addr", "phone", "ph", "no", "number", "num",
                  "mobile", "mob", "cell", "contact", "direct", "personal", "primary", "tel", "telephone", "voice",
                  "google", "work", "home", "office", "alt", "alternate", "s", "of", "the", "nos", "numbers"}
# the part before the @ of a company's shared mailbox: no one person's own address
ROLE_ADDRESSES = frozenset("jobs hr info noreply no-reply careers recruiting recruitment support admin team payroll ap ar "
                           "accounts accounting billing invoice invoices invoicing finance timesheet timesheets contact "
                           "office sales help helpdesk".split())
_EMAIL_WORDS = {"email", "mail", "emails"}
_WORD = re.compile(r"[a-z0-9]+")
_PHONE_WORDS = {"phone", "ph", "mobile", "mob", "cell", "tel", "telephone", "voice", "contact"}


@functools.lru_cache(maxsize=100_000)
def _fold(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def name_words(name) -> list[str]:
    """The words of a person's name that identify them (three letters or more)."""
    return [w for w in re.sub(r"[^a-z ]", " ", _fold(name)).split() if len(w) >= 3]


def name_key(name) -> str:
    """Every word of the name, folded, in any order (collect.person_key's rule)."""
    toks = _fold(name).split()
    if not any(sum(ch.isalpha() for ch in t) >= 2 for t in toks):
        return ""
    return " ".join(sorted(toks))


def _variant_words(v) -> list[str]:
    """A value's words for joining spellings of one name: folded, a trailing "- I", " II" or " 1" marker left out."""
    t = " ".join(str(v or "").split())
    t = re.sub(r"(?<=[A-Za-z])[\s\-\u2013]+(?:[IVX]{1,3}|\d{1,2})\s*$", "", t) or t
    return _fold(t).split()


def _one_edit(a: str, b: str, *, changed: bool = True) -> bool:
    """a and b differ by one letter: one added, dropped, two next to each other swapped, or (changed) one changed."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return (changed and len(diff) == 1) or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]]
                                               and a[diff[1]] == b[diff[0]])
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


@functools.lru_cache(maxsize=100_000)
def _undoubled(w: str) -> str:
    return re.sub(r"(.)\1+", r"\1", w)


def _one_doubling(a: str, b: str) -> bool:
    """One word written with other doubled letters ("castelano" / "castellano"), five letters or more."""
    return min(len(a), len(b)) >= 5 and _undoubled(a) == _undoubled(b)


@functools.lru_cache(maxsize=200_000)
def _near_word(a: str, b: str) -> bool:
    """Two words of names that may be one word: one letter off; other letters doubled; a long one two letters off ("castellano" /
    "castellannos"); or the short form people write of a long one ("mohd" / "mohammed": its first and last letters and
    others between in their order, one vowel at most)."""
    if min(len(a), len(b)) < 3:
        return False
    if _one_edit(a, b) or _one_doubling(a, b):
        return True
    s, l = (a, b) if len(a) <= len(b) else (b, a)
    if s[0] != l[0]:
        return False
    if len(s) >= 8:
        return any(_one_edit(l[:i] + l[i + 1:], s) for i in range(1, len(l))) if len(l) > len(s) else False
    it = iter(l)
    return (len(l) >= len(s) + 3 and len(s) >= 4 and s[-1] == l[-1] and sum(ch in "aeiou" for ch in s) <= 1
            and all(ch in it for ch in s))


def _words_alike(wa: Sequence[str], wb: Sequence[str], one_word: bool) -> bool:
    short, left = (wa, list(wb)) if len(wa) <= len(wb) else (wb, list(wa))
    full = 0
    for w in sorted(short, key=len, reverse=True):
        hit = next((x for x in left if x == w), None) or next(
            (x for x in left if _near_word(w, x) or (min(len(x), len(w)) == 1 and x[:1] == w[:1])), None)
        if hit is None:
            return False
        left.remove(hit)
        full += len(w) >= 3 and len(hit) >= 3
    return full >= 2 or (one_word and full == 1 and len(short) == 1 and len(short[0]) >= 5)


def names_alike(a, b, *, one_word: bool = False) -> bool:
    """Two names that may be one person's: every word of the shorter one is a word of the longer (_near_word, or
    an initial of it, counts), and two words or more are (one_word: a single name of five letters or more too). Two words
    of one may be written as one in the other ("Dana Maria Whitfield" / "Danamaria Whitfield"). More open than collect's
    same_groups on purpose: it only marks, or joins with facts beside it (collect._same_by_facts)."""
    wa, wb = _variant_words(a), _variant_words(b)
    if _words_alike(wa, wb, one_word):
        return True
    for x, y in ((wa, wb), (wb, wa)):
        for i in range(len(x) - 1):
            if len(x) >= 3 and len(x[i]) + len(x[i + 1]) >= 6 and min(len(x[i]), len(x[i + 1])) >= 2:
                if _words_alike([*x[:i], x[i] + x[i + 1], *x[i + 2:]], y, False):
                    return True
    return False


def email_text(conn: sqlite3.Connection, item: int) -> str:
    """An email's whole text (a long one is kept packed beside its first part)."""
    row = conn.execute("SELECT body_text, body_full FROM items WHERE id = ?", (item,)).fetchone()
    if row and row[1] is not None:
        try:
            return zlib.decompress(row[1]).decode("utf-8", "replace")
        except (zlib.error, TypeError):
            pass
    return str((row[0] if row else "") or "")


def contact_column(head) -> str:
    """"email" or "phone" for a column headed only as a contact ("Email ID", "DIRECT PH.NO", "Mobile Number");
    "" for any other column, and for one headed for another party ("AP Email ID", "Invoicing Email id")."""
    words = _fold(head).replace("e mail", "email").split()
    if not words or any(w not in _CONTACT_WORDS for w in words):
        return ""
    if any(w in _EMAIL_WORDS for w in words):
        return "email"
    if any(w in _PHONE_WORDS for w in words):
        return "phone"
    return ""


def _local_has(email: str, words: Sequence[str], need: int = 2) -> bool:
    local = re.sub(r"[^a-z]", "", email.split("@", 1)[0].lower())
    return len(words) >= need and sum(1 for w in set(words) if w in local) >= need


def _holds_name(email: str, words: Sequence[str]) -> bool:
    """The part before the @ holds the person's name, well enough to be theirs by that alone: two words and eight
    letters of it, and every word of it unless it is a personal (public mail) address ("samlee@…" at some company is no
    Sam Lee Carter's); and it does not go on with another name where theirs would stand ("omarkumarsato72@…" is not
    Omar Kumar Haddad's). What is left of a word or two ("dev", "work") says nothing."""
    local, ws = re.sub(r"[^a-z]", "", email.split("@", 1)[0].lower()), sorted(set(words), key=len, reverse=True)
    hit = [w for w in ws if w in local]
    if len(hit) < 2:
        return False
    for w in hit:
        local = local.replace(w, " ")
    rest = [x for x in local.split() if len(x) >= 5]
    out = [w for w in ws if w not in hit]
    near = [w for w in out if any(_near_word(w, x) for x in rest)]         # the surname, a letter or two off
    if sum(map(len, hit + near)) < 8 or (len(hit) + len(near) < len(ws) and not is_public_domain(email.rsplit("@", 1)[-1])):
        return False
    return bool(near) or not out or not rest or any(x.startswith(w[:4]) or w.startswith(x[:4]) for w in out for x in rest)


def _best_fit(email: str, rids: Iterable[str], words: dict[str, list[str]]) -> set[str]:
    """The one of these people whose name the address holds the most words of ("omarkumarhaddad72" is Omar Kumar
    Haddad's, not Omar Kumar Sato's), or no one when two are alike."""
    local = re.sub(r"[^a-z]", "", email.split("@", 1)[0].lower())
    fit = {rid: sum(len(x) for x in set(words.get(rid) or []) if len(x) >= 3 and x in local) for rid in rids}
    best = [rid for rid, n in fit.items() if n and n == max(fit.values())]
    return set(best) if len(best) == 1 else set()


_OPENS = re.compile(r"[\s'\"*)]*[<\[(]\s*(?:mailto:\s*)?")                    # Ravi Kumar <…>, 'Ravi Kumar' [mailto:…]
_LABEL_END = re.compile(r"(?:^|[^a-z])e-?mails?(?:\s*-?\s*(?:id|address|addr|no))?[\s:=*|\-\u2013]*$")


def _beside(before: str, between: str, email: str, words: Sequence[str]) -> bool:
    """Is this address, the first after a person's full name, written as that person's own? before: what stands before
    the name; between: what stands between the name and the address."""
    if _OPENS.fullmatch(between):
        return True
    t = between.casefold()
    if re.search(r"[;<>@\[\]]", t) or not _LABEL_END.search(t):
        return False
    mine = _local_has(email, words, 1)
    if not mine and not re.search(r"[:=|\u2013-]\s*$", before):     # "… ask Ravi Kumar. Email: dana@…" is about Dana
        return False
    label = set(_fold(before[-60:]).split())
    other = [w for w in re.sub(r"[^a-z]+", " ", t).split() if w not in _CONTACT_WORDS and w not in label]
    return not other or (mine and len(other) <= 3)


def _name_rx(words: Sequence[str]) -> re.Pattern:
    return re.compile(r"(?<!\w)" + r"[\s.,'\u2019\-]{1,3}".join(map(re.escape, words)) + r"(?!\w)", re.I)


def _own_beside(flat: str, rx: re.Pattern, words: Sequence[str], header_only: bool = False) -> list[str]:
    """The addresses a text (its spaces made single) writes right after this name as the person's own."""
    out = []
    for m in rx.finditer(flat):
        e = textutil.EMAIL_RE.search(flat, m.end(), m.end() + BESIDE_CHARS + 80)
        if e is None or e.start() - m.end() > BESIDE_CHARS:
            continue
        before, between = flat[max(0, m.start() - 60): m.start()], flat[m.end(): e.start()]
        if header_only and not (_OPENS.fullmatch(between) and re.search(r"(?:^|[:;,<>'\"\]]|\b(?:from|to|cc)\b:?)\s*$", before, re.I)):
            continue
        if _beside(before, between, e.group(0), words):
            out.append(e.group(0).lower().strip(".'"))
    return out


def _emails(text) -> list[str]:
    return [m.group(0).lower() for m in textutil.EMAIL_RE.finditer(str(text or ""))]


def _phones(text) -> list[str]:
    out = []
    for m in _PHONE.finditer(str(text or "")):
        k = textutil.norm_phone(m.group(0))
        if k and 11 <= len(k) <= 14 and not re.search(r"(?:19|20)\d\d$", k[-6:] if k.startswith("+1") else ""):
            out.append(k)
    return out


def _looks_like_name(v) -> bool:
    s = str(v or "").strip()
    return 3 <= len(s) <= 60 and not re.search(r"[\d@/]", s) and len(name_words(s)) >= 2


@dataclass
class Found:
    """One person's candidate values: value -> way -> the sources (refs) that show it."""
    email: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    phone: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    shared: set[str] = field(default_factory=set)      # "email", "phone": a value fits others of the list as well
    spelled: str = ""                                   # the other spelling of the name an address was found under

    def add(self, role: str, value: str, way: str, ref: str | None) -> None:
        d = self.email if role == "email" else self.phone
        refs = d.setdefault(value, {}).setdefault(way, [])
        if ref and ref not in refs and len(refs) < 50:
            refs.append(ref)

    def others(self, role: str, value: str) -> list[str]:
        """The other values some way gives, the best backed first."""
        d = self.email if role == "email" else self.phone
        back = {v: sum(len(r) for w, r in ways.items() if w in STRONG and w != "address") for v, ways in d.items() if v != value}
        return sorted((v for v, n in back.items() if n), key=lambda v: -back[v])

    def best(self, role: str) -> tuple[str, list[str], str] | tuple[None, list[str], str]:
        """(value, its sources, how) for the best supported value; (None, [options], "tie") when two are backed
        exactly alike. Only the STRONG ways make a value; "near" decides between them."""
        d = self.email if role == "email" else self.phone
        scored = []
        for v, ways in d.items():
            strong = [w for w in ways if w in STRONG]
            if not strong:
                continue
            near = len(ways.get("near") or [])
            score = (len(strong), sum(len(ways[w]) for w in strong), -min(STRONG.index(w) for w in strong), near)
            scored.append((score, v, ways))
        if not scored:
            return None, [], ""
        scored.sort(key=lambda x: x[0], reverse=True)
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            return None, [v for _s, v, _w in scored[:5]], "tie"
        _s, v, ways = scored[0]
        refs = list(dict.fromkeys(r for w in ways.values() for r in w))[:50]
        return v, refs, ", ".join(sorted(ways))


class Finder:
    """Looks people up in one mailbox (its mail.db connection, with the index attached as ix when it has one)."""

    def __init__(self, conn: sqlite3.Connection, has_ix: bool):
        self.conn, self.has_ix = conn, has_ix
        self._rows: dict[str, list[tuple[str, list[str], list[str], bool]]] | None = None
        self._header: dict[str, set[str]] | None = None
        self._addr_owner: dict[str, set[str]] | None = None
        self._addr_item: dict[str, int] | None = None
        self._written: dict[str, str] = {}              # name key -> the name as first written

    # ------------------------------------------------------------------ spreadsheet rows
    def _sheet_rows(self) -> dict[str, list[tuple[str, list[str], list[str], bool]]]:
        """name key -> [(row ref, emails, phones, the name is the row's first name)] for every row that names a
        person and has a value under a column headed only as a contact."""
        if self._rows is not None:
            return self._rows
        out: dict[str, list] = defaultdict(list)
        if self.has_ix:
            try:
                heads = {(b, t, s): json.loads(h or "[]") for b, t, s, h in
                         self.conn.execute("SELECT blob, tab, seg, header FROM ix.sheet_tables")}
                # (a column with no heading, "Column 4", or a table whose first row is a record already: "bare", where a
                # cell that is an address is one, and is the person's only when it holds part of their name)
                bare = {k for k, h in heads.items() if any(textutil.EMAIL_RE.search(str(x or "")) for x in h)}
                kinds = {k: ["bare" if k in bare or re.fullmatch(r"Column \d+", str(x)) else contact_column(x) for x in h]
                         for k, h in heads.items()}
                name_cols = {k: [i for i, x in enumerate(h) if {"name", "names"} & set(_fold(x).split())]
                             for k, h in heads.items() if k not in bare}
                for b, t, s, r, cells, role in self.conn.execute(
                        "SELECT blob, tab, seg, row_no, cells, role FROM ix.sheet_rows WHERE role IN ('data', 'header')"):
                    kind, named = kinds.get((b, t, s)) or [], name_cols.get((b, t, s)) or ()
                    if not (any(kind) or named) or (role == "header" and (b, t, s) not in bare):
                        continue
                    try:
                        cs = json.loads(cells or "[]")
                    except ValueError:
                        continue
                    for i in named:                  # every name the sheets write, also with no address beside it
                        if i < len(cs) and _looks_like_name(cs[i]) and (key := name_key(cs[i])):
                            self._written.setdefault(key, " ".join(str(cs[i]).split()))
                    mails = [e for i, c in enumerate(cs) if i < len(kind) and kind[i] == "email" for e in _emails(c)]
                    phones = [p for i, c in enumerate(cs) if i < len(kind) and kind[i] == "phone" for p in _phones(c)]
                    loose = [c.strip().lower() for i, c in enumerate(cs) if i < len(kind) and kind[i] == "bare"
                             and isinstance(c, str) and textutil.EMAIL_RE.fullmatch(c.strip())]
                    if not (mails or phones or loose):
                        continue
                    names = [c for i, c in enumerate(cs) if (i >= len(kind) or kind[i] in ("", "bare")) and _looks_like_name(c)]
                    for k, nm in enumerate(names):
                        key = name_key(nm)
                        if key:
                            self._written.setdefault(key, " ".join(str(nm).split()))
                            if mails or phones:
                                out[key].append((f"s:{b}:{t}:{s}:{r}", mails, phones, k == 0))
                            if loose:
                                out[key].append((f"s:{b}:{t}:{s}:{r}", loose, [], False))
            except sqlite3.Error:
                pass
        self._rows = dict(out)
        return self._rows

    # ------------------------------------------------------------------ email headers
    def _headers(self) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, int]]:
        if self._header is not None:
            return self._header, self._addr_owner, self._addr_item
        by_name: dict[str, set[str]] = defaultdict(set)
        owners: dict[str, set[str]] = defaultdict(set)
        first_item: dict[str, int] = {}
        self._addr_items = defaultdict(list)
        rows = list(self.conn.execute("SELECT id, sender_name, sender_email FROM items WHERE sender_email != ''"))
        rows += list(self.conn.execute("SELECT item_id, name, email FROM recipients WHERE email != ''"))
        for item, nm, em in rows:
            em = str(em or "").strip().lower()
            if "@" not in em:
                continue
            first_item.setdefault(em, int(item))
            if len(self._addr_items[em]) < 50 and int(item) not in self._addr_items[em]:
                self._addr_items[em].append(int(item))
            key = name_key(nm) if _looks_like_name(nm) else ""
            if key:
                self._written.setdefault(key, " ".join(str(nm).strip("' ").split()))
                by_name[key].add(em)
                owners[em].add(key)
        self._header, self._addr_owner, self._addr_item = dict(by_name), dict(owners), first_item
        return self._header, self._addr_owner, self._addr_item

    # ------------------------------------------------------------------ the lookup
    def find(self, people: dict[str, Sequence[str]]) -> dict[str, Found]:
        """people: record id -> the names it is written with. Returns record id -> Found."""
        out = {rid: Found() for rid in list(people)[:MAX_NAMES]}
        keys = {rid: {name_key(n) for n in names if name_key(n)} for rid, names in people.items() if rid in out}
        words = {rid: max((name_words(n) for n in names), key=len, default=[]) for rid, names in people.items()
                 if rid in out}
        key_of = defaultdict(set)
        for rid, ks in keys.items():
            for k in ks:
                key_of[k].add(rid)
        rows = self._sheet_rows()
        for rid, ks in keys.items():
            for k in ks:
                for ref, mails, phones, first in rows.get(k, ()):
                    for e in mails:
                        if first or _local_has(e, words[rid], 1):
                            out[rid].add("email", e, "own_column", ref)
                    if first:
                        for p in phones:
                            out[rid].add("phone", p, "own_column", ref)
        by_name, owners, item_of = self._headers()
        for rid, ks in keys.items():
            for k in ks:
                for e in by_name.get(k, ()):
                    if len(owners.get(e, ())) == 1:          # an address shown with one person's name only
                        out[rid].add("email", e, "header", f"e:{item_of[e]}" if e in item_of else None)
        locals_ = {e: re.sub(r"[^a-z]", "", e.split("@", 1)[0]) for e in item_of}
        for rid, w in words.items():
            ws = list(set(w))
            if len(ws) < 2:
                continue
            for e, local in locals_.items():
                if sum(1 for x in ws if x in local) >= 2 and not (owners.get(e, set()) - keys[rid]) and _holds_name(e, ws):
                    for item in self._addr_items.get(e) or [item_of[e]]:
                        out[rid].add("email", e, "address", f"e:{item}")
        self._resumes(out, words, people)
        self._near(out, people, words)
        self._in_files(out, people, words)
        self._other_spellings({rid: f for rid, f in out.items() if not f.email}, people, keys, words)
        # a value one way gives to two different people is no one's (two spellings of one name are one person)
        for role in ("email", "phone"):
            given: dict[tuple[str, str], set[str]] = defaultdict(set)
            for rid, f in out.items():
                for v, ways in (f.email if role == "email" else f.phone).items():
                    for w in ways:
                        given[(v, w)].add(rid)
            for (v, w), rids in given.items():
                if len(rids) > 1 and not self._one_name(rids, people):
                    if role == "email" and w in ("address", "resume"):   # written like one of them more than the others
                        rids = rids - _best_fit(v, rids, words)
                    for rid in rids:
                        out[rid].shared.add(role)
                        d = out[rid].email if role == "email" else out[rid].phone
                        d.get(v, {}).pop(w, None)
                        if v in d and not d[v]:
                            del d[v]
        return out

    @staticmethod
    def _one_name(rids: Iterable[str], people: dict[str, Sequence[str]]) -> bool:
        rids = list(rids)
        return len(rids) <= 6 and all(any(names_alike(x, y) for x in people[a][:MAX_SPELLINGS] for y in people[b][:MAX_SPELLINGS])
                                      for i, a in enumerate(rids) for b in rids[i + 1:])

    # ------------------------------------------------------------------ the name spelled another way
    def _other_spellings(self, blank: dict[str, Found], people: dict[str, Sequence[str]], keys: dict[str, set[str]],
                         words: dict[str, list[str]]) -> None:
        """For people nothing gave an address yet: one found under a name that is theirs spelled another way."""
        if not blank:
            return
        rows, (by_name, owners, item_of) = self._sheet_rows(), self._headers()
        listed = {k: rid for rid, ks in keys.items() for k in ks}
        near: dict[str, set[str]] = defaultdict(set)             # the first letters of a word -> the names that hold one
        for k in {*rows, *by_name, *listed, *self._written}:
            for w in k.split():
                if len(w) >= 3:
                    near[w[:4]].add(k)
        shown = lambda k: self._written.get(k) or next((n for n in people.get(listed.get(k, ""), ()) if name_key(n) == k), k)  # noqa: E731

        def beside(name: str) -> set[str]:
            return {k for w in _fold(name).split() if len(w) >= 3 for k in near.get(w[:4], ())}

        def fits(name: str, rid: str) -> bool:
            return any(names_alike(name, n) for n in people[rid][:MAX_SPELLINGS])

        def only_theirs(name: str, rid: str) -> bool:
            """Every name of the mailbox this spelling may stand for may stand for this person too."""
            return all(fits(shown(k), rid) for k in beside(name) if names_alike(shown(k), name))

        for rid, f in blank.items():
            if len(words[rid]) < 2:
                continue
            got: dict[str, tuple[str, list[str]]] = {}
            for k in {k for n in people[rid][:MAX_SPELLINGS] for k in beside(n)}:
                if k in listed and not (listed[k] != rid and self._one_name([rid, listed[k]], people)):
                    continue
                name = shown(k)
                if not fits(name, rid):
                    continue
                mails = [(e, ref) for ref, ms, _p, _first in rows.get(k, ()) for e in ms]
                mails += [(e, f"e:{i}") for e in by_name.get(k, ()) for i in self._addr_items.get(e, ())]
                mails = [(e, ref) for e, ref in mails if is_public_domain(e.rsplit("@", 1)[1]) and _local_has(e, words[rid], 1)
                         and all(fits(shown(o), rid) for o in owners.get(e, ()))]
                if mails and only_theirs(name, rid):
                    for e, ref in mails:
                        got.setdefault(e, (name, []))[1].append(ref)
            if not got:                       # "Omar Haddad <…>" inside an email, for Omar Kumar Haddad
                for name, e, ref in self._short_in_emails(people[rid][:MAX_SPELLINGS]):
                    if is_public_domain(e.rsplit("@", 1)[1]) and _local_has(e, words[rid], 1) and only_theirs(name, rid):
                        got.setdefault(e, (name, []))[1].append(ref)
            for e, (name, refs) in got.items():
                f.spelled = f.spelled or name
                for ref in refs:
                    f.add("email", e, "spelling", ref)

    def _short_in_emails(self, names: Sequence[str]) -> list[tuple[str, str, str]]:
        """[(name as written, address, ref)]: these names with one word left out, written with an address in an email's
        own quoted headers ("From: Omar Haddad <…>")."""
        out = []
        for name in names:
            ws = [w for w in _fold(name).split() if w.isalpha()]
            for short in dict.fromkeys(tuple(ws[:i] + ws[i + 1:]) for i in range(len(ws))) if 3 <= len(ws) <= 5 else ():
                if sum(len(w) >= 3 for w in short) < 2:
                    continue
                rx = _name_rx(short)
                for item, text in self._emails_with(" ".join(short)):
                    out += [(" ".join(short), e, f"e:{item}") for e in
                            _own_beside(" ".join(text.split()), rx, name_words(name), header_only=True)]
        return out

    def _emails_with(self, phrase: str) -> Iterable[tuple[int, str]]:
        try:
            ids = [r[0] for r in self.conn.execute("SELECT rowid FROM fts WHERE fts MATCH ? LIMIT ?",
                                                    (f'"{phrase}"', MAX_NEAR_EMAILS))]
        except sqlite3.Error:
            return
        for item in ids:
            yield item, email_text(self.conn, item)

    # ------------------------------------------------------------------ files
    def _in_files(self, out: dict[str, Found], people: dict[str, Sequence[str]], words: dict[str, list[str]]) -> None:
        """Addresses a file (a work order, a saved email, a form) writes right after a person's full name. Spreadsheets
        are left to their rows, where the column says whose an address is."""
        if not self.has_ix:
            return
        by_word: dict[str, list[tuple[str, tuple[str, ...], re.Pattern]]] = defaultdict(list)
        for rid, names in people.items():
            if rid not in out:
                continue
            for ws in dict.fromkeys(tuple(_fold(n).split()) for n in names[:MAX_SPELLINGS]):
                if len(ws) >= 2 and len(" ".join(ws)) >= 6:
                    by_word[max(ws, key=len)].append((rid, ws, _name_rx(ws)))
        if not by_word:
            return
        try:
            rows = self.conn.execute("SELECT blob, text FROM ix.att_text WHERE text LIKE '%@%' AND blob NOT IN "
                                     "(SELECT blob FROM ix.sheet_tabs)")
            for blob, text in rows:
                flat = ""
                have = set(_WORD.findall(str(text).lower()))
                for w in have & by_word.keys():
                    for rid, ws, rx in by_word[w]:
                        if have.issuperset(ws):
                            flat = flat or " ".join(str(text).split())
                            for e in _own_beside(flat, rx, words[rid]):
                                out[rid].add("email", e, "written", f"f:{blob}")
        except sqlite3.Error:
            return

    def _resumes(self, out: dict[str, Found], words: dict[str, list[str]], people: dict[str, Sequence[str]]) -> None:
        if not self.has_ix:
            return
        full: dict[str, set[str]] = defaultdict(set)          # a person's name as folded words -> who
        for rid, names in people.items():
            for n in names[:MAX_SPELLINGS] if rid in out else ():
                if len(name_words(n)) >= 2:
                    full[_fold(n)].add(rid)
        starts = defaultdict(list)
        for n in full:
            starts[n.split()[0]].append(n)
        try:
            rows = self.conn.execute("SELECT blob, filename, text FROM ix.att_text WHERE is_resume = 1 "
                                     "AND text IS NOT NULL").fetchall()
        except sqlite3.Error:
            return
        for blob, fn, text in rows:
            f = re.sub(r"[^a-z]", "", _fold(fn))
            fit = {rid: n for rid, w in words.items() if len(w) >= 2 and (n := sum(1 for x in set(w) if x in f)) >= 2}
            hits = [rid for rid, n in fit.items() if n == max(fit.values())]
            if not hits:                     # a file named for no one, headed by a person's full name
                head = _fold(str(text or "")[:RESUME_NAME])
                at = {n for w in head.split() for n in starts.get(w, ()) if f" {n} " in f" {head} "}
                hits = list(set().union(*(full[n] for n in at))) if at else []
            if len(hits) != 1:
                continue                     # a file named for no one, or for several people
            top = str(text or "")[:RESUME_TOP]
            # the first: a resume's own, before any reference's (never the info@ of the company that sent it on)
            for e in [x for x in _emails(top) if x.split("@", 1)[0] not in ROLE_ADDRESSES][:1]:
                out[hits[0]].add("email", e, "resume", f"f:{blob}")
            for p in _phones(top)[:1]:
                out[hits[0]].add("phone", p, "resume", f"f:{blob}")

    def _near(self, out: dict[str, Found], people: dict[str, Sequence[str]], words: dict[str, list[str]]) -> None:
        """Phones written just after a person's full name, and addresses there holding their name, in emails."""
        # every way the name is written: one sheet's "Priya Nair 1" never hides the "Priya Nair" of the emails
        full = {rid: list(dict.fromkeys(" ".join(_fold(n).split()) for n in names))[:MAX_SPELLINGS]
                for rid, names in people.items() if rid in out}
        seen_by: dict[str, set[str]] = defaultdict(set)
        found: dict[str, Counter] = defaultdict(Counter)
        refs: dict[tuple[str, str], list[str]] = defaultdict(list)
        for rid, name in ((rid, name) for rid, names in full.items() for name in names):
            ws = name.split()
            if len(ws) < 2 or len(name) < 6:
                continue
            rx = _name_rx(ws)
            for item, text in self._emails_with(" ".join(w for w in ws if w.isalnum())):
                for e in _own_beside(" ".join(text.split()), rx, words[rid]):
                    out[rid].add("email", e, "written", f"e:{item}")
                low = " ".join(re.sub(r"[^a-z0-9@.+\-() ]", " ", text.lower()).split())
                at = low.find(name)
                while at >= 0:
                    window = low[at + len(name): at + len(name) + NEAR_CHARS]
                    for p in set(_phones(window)):
                        found[rid][p] += 1
                        seen_by[p].add(rid)
                        if len(refs[(rid, p)]) < 50:
                            refs[(rid, p)].append(f"e:{item}")
                    for e in set(_emails(window)):
                        if _holds_name(e, words[rid]):
                            out[rid].add("email", e, "address", f"e:{item}")
                    at = low.find(name, at + 1)
        for rid, c in found.items():
            for p, _n in c.items():
                if len(seen_by[p]) == 1:
                    for ref in dict.fromkeys(refs[(rid, p)]):
                        out[rid].add("phone", p, "near", ref)


_HOW = {"people": "the mailbox's address book", "own_column": "a spreadsheet row naming them, in its own contact column",
        "header": "emails sent from or to them under their full name", "resume": "the resume filed under their name",
        "written": "an email or a file that writes it right after their full name",
        "spelling": "the same name spelled another way", "address": "an address that holds their name", "near": "emails that write it after their name"}


def how_words(how: str) -> str:
    """"own_column, resume" in words: "a spreadsheet row naming them, in its own contact column; the resume …"."""
    return "; ".join(_HOW.get(w.strip(), w.strip()) for w in str(how or "").split(",") if w.strip())


def shown_phone(key: str) -> str:
    """"+12025550142" as "(202) 555-0142"; another country's number as written with its +."""
    try:
        return textutil.phone_shown(key)
    except Exception:  # noqa: BLE001
        return key


def finder(conn: sqlite3.Connection, has_ix: bool) -> Finder:
    return Finder(conn, has_ix)


def names_of(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if isinstance(v, str) and v.strip()))
