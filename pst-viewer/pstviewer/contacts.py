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
  near        a phone written just after the person's full name in two or more emails, and never after another
              listed person's name: it only decides between values another way gives, never fills a cell alone.

Values given to two different people by the same way are dropped (a shared mailbox, an office number). The
value with the most support wins; a tie is no value (the options are kept for the cell's note). Nothing here
names a business domain: the words are those of contact columns, names and addresses."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import textutil

STRONG = ("people", "own_column", "header", "resume", "address")      # most trusted first: breaks a tie
# a phone as people write one: (202) 555-0142, 202-555-0142, 202.555.0142, +1 202 555 0142 (never an id or a date)
_PHONE = re.compile(r"(?<![\w+])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\w-])|"
                    r"(?<![\w+])\+(?!1)\d{1,3}[\s.-]\d{2,5}(?:[\s.-]\d{2,5}){1,3}(?![\w-])")
NEAR_CHARS = 300                  # how far after a full name a phone may be written to count as near it
RESUME_TOP = 2_500                # characters at the top of a resume read for its address and phone
MAX_NAMES = 5_000                 # names looked up in one call (more: the rest are not looked up)
MAX_NEAR_EMAILS = 200             # emails read per name for phones near it
MAX_SPELLINGS = 6                 # ways one person's name is written that are looked for in emails
_CONTACT_WORDS = {"email", "e", "mail", "emails", "id", "address", "addr", "phone", "ph", "no", "number", "num",
                  "mobile", "mob", "cell", "contact", "direct", "personal", "primary", "tel", "telephone", "voice",
                  "google", "work", "home", "office", "alt", "alternate", "s", "of", "the", "nos", "numbers"}
_EMAIL_WORDS = {"email", "mail", "emails"}
_PHONE_WORDS = {"phone", "ph", "mobile", "mob", "cell", "tel", "telephone", "voice", "contact"}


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


def _best_fit(email: str, rids: Iterable[str], words: dict[str, list[str]]) -> set[str]:
    """The one of these people whose name the address holds the most words of ("omarkumarhaddad72" is Omar Kumar
    Haddad's, not Omar Kumar Sato's), or no one when two are alike."""
    local = re.sub(r"[^a-z]", "", email.split("@", 1)[0].lower())
    fit = {rid: sum(len(x) for x in set(words.get(rid) or []) if len(x) >= 3 and x in local) for rid in rids}
    best = [rid for rid, n in fit.items() if n and n == max(fit.values())]
    return set(best) if len(best) == 1 else set()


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

    def add(self, role: str, value: str, way: str, ref: str | None) -> None:
        d = self.email if role == "email" else self.phone
        refs = d.setdefault(value, {}).setdefault(way, [])
        if ref and ref not in refs and len(refs) < 50:
            refs.append(ref)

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
                kinds = {k: [contact_column(x) for x in h] for k, h in heads.items()}
                for b, t, s, r, cells in self.conn.execute(
                        "SELECT blob, tab, seg, row_no, cells FROM ix.sheet_rows WHERE role = 'data'"):
                    kind = kinds.get((b, t, s)) or []
                    if not any(kind):
                        continue
                    try:
                        cs = json.loads(cells or "[]")
                    except ValueError:
                        continue
                    mails = [e for i, c in enumerate(cs) if i < len(kind) and kind[i] == "email" for e in _emails(c)]
                    phones = [p for i, c in enumerate(cs) if i < len(kind) and kind[i] == "phone" for p in _phones(c)]
                    if not (mails or phones):
                        continue
                    names = [c for i, c in enumerate(cs) if (i >= len(kind) or not kind[i]) and _looks_like_name(c)]
                    for k, nm in enumerate(names):
                        key = name_key(nm)
                        if key:
                            out[key].append((f"s:{b}:{t}:{s}:{r}", mails, phones, k == 0))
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
                if sum(1 for x in ws if x in local) >= 2 and not (owners.get(e, set()) - keys[rid]):
                    for item in self._addr_items.get(e) or [item_of[e]]:
                        out[rid].add("email", e, "address", f"e:{item}")
        self._resumes(out, words)
        self._near(out, people, words)
        # a value one way gives to two different people is no one's
        for role in ("email", "phone"):
            given: dict[tuple[str, str], set[str]] = defaultdict(set)
            for rid, f in out.items():
                for v, ways in (f.email if role == "email" else f.phone).items():
                    for w in ways:
                        given[(v, w)].add(rid)
            for (v, w), rids in given.items():
                if len(rids) > 1:
                    if role == "email" and w in ("address", "resume"):   # written like one of them more than the others
                        rids = rids - _best_fit(v, rids, words)
                    for rid in rids:
                        out[rid].shared.add(role)
                        d = out[rid].email if role == "email" else out[rid].phone
                        d.get(v, {}).pop(w, None)
                        if v in d and not d[v]:
                            del d[v]
        return out

    def _resumes(self, out: dict[str, Found], words: dict[str, list[str]]) -> None:
        if not self.has_ix:
            return
        try:
            rows = self.conn.execute("SELECT blob, filename, text FROM ix.att_text WHERE is_resume = 1 "
                                     "AND text IS NOT NULL").fetchall()
        except sqlite3.Error:
            return
        for blob, fn, text in rows:
            f = re.sub(r"[^a-z]", "", _fold(fn))
            fit = {rid: n for rid, w in words.items() if len(w) >= 2 and (n := sum(1 for x in set(w) if x in f)) >= 2}
            hits = [rid for rid, n in fit.items() if n == max(fit.values())]
            if len(hits) != 1:
                continue                     # a file named for no one, or for several people
            top = str(text or "")[:RESUME_TOP]
            for e in _emails(top)[:1]:                # the first: a resume's own, before any reference's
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
            phrase = '"' + " ".join(w for w in ws if w.isalnum()) + '"'
            try:
                ids = [r[0] for r in self.conn.execute("SELECT rowid FROM fts WHERE fts MATCH ? LIMIT ?",
                                                        (phrase, MAX_NEAR_EMAILS))]
            except sqlite3.Error:
                continue
            for item in ids:
                row = self.conn.execute("SELECT coalesce(body_full, body_text, '') FROM items WHERE id = ?",
                                        (item,)).fetchone()
                text = str(row[0] if row else "")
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
                        if _local_has(e, words[rid]):
                            out[rid].add("email", e, "address", f"e:{item}")
                    at = low.find(name, at + 1)
        for rid, c in found.items():
            for p, _n in c.items():
                if len(seen_by[p]) == 1:
                    for ref in dict.fromkeys(refs[(rid, p)]):
                        out[rid].add("phone", p, "near", ref)


_HOW = {"people": "the mailbox's address book", "own_column": "a spreadsheet row naming them, in its own contact column",
        "header": "emails sent from or to them under their full name", "resume": "the resume filed under their name",
        "address": "an address that holds their name", "near": "emails that write it after their name"}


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
