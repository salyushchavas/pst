"""Made-up mailboxes and a scripted AI for the collect engine tests (no real AI, no network).

Mailbox(root) collects emails (with spreadsheet or text attachments) and address-book cards, then build() writes
mail.db, blobs/ and the real pre-index (the same code that indexes an uploaded mailbox). FakeAI answers the
engine's three request kinds from a ground truth, like a careful reader: the mapping by column names (plus
aliases), the extraction by finding each truth record's values in the numbered DATA lines, the matching as told.
It is thread-safe and counts what it was sent."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pstviewer import store
from pstviewer.aitypes import ChatRequest

import fake_ai

OWNER = ("Dana Whitfield", "dana@fabrikam.test")


# ---------------------------------------------------------------------------------------------- names
_FIRST = ("Kavya Ravi Rhea Dana Arjun Meera Tomas Ines Lena Omar Priya Sanjay Elif Jonas Marta Kenji Aisha Bruno Chiara "
          "Diego Farah Gita Hugo Ilya Jana Kofi Lars Mina Nadia Oskar Pia Rafael Sofia Teo Uma Vera Wim Yara Zane Anouk "
          "Bilal Cora Dmitri Esme Femi Greta Hamid Isla Joao Kira Leo Mae Nils Olga Pavel Quinn Rosa Sven Tara Ugo "
          "Vida Wren Xena Yusuf Zoe Alba Ciro Dara Emil Fern Gael Hana Ivo Jude Kai Lior Maya Noor Odin Pax Rumi Sage "
          "Tove Ulla Vito Wanda Yves Zara Abel Bea Cyrus Della Ezra Flor Gus Hedda Iker").split()
_LAST = ("Raghunathan Kumar Castellan Whitfield Okafor Lindqvist Moreau Tanaka Haddad Novak Ferreira Kowalski Ibsen "
         "Marchetti Duarte Nakamura Osei Petrov Quintero Rasmussen Sorensen Takahashi Ulrich Varga Weber Yilmaz "
         "Zielinski Abara Brandt Cardoso Dvorak Eriksen Falk Gallo Holm Iqbal Jansen Keller Lund Mendes Nilsen "
         "Orlov Pires Rossi Silva Thorsen Unger Vidal Wolff Xu Young Zamora Achebe Bauer Costa Dahl Engel Fischer "
         "Graf Hayes Ivanova Jovanovic Kern Lopes Mayer Nunes Otto Park Reyes Santos Toth Vogel Walsh Yates Zeller "
         "Aalto Berg Cruz Diaz Ekman Fox Gray Hahn Ito Joshi Kato Lowe Moss Nash Ortiz Pike Quist Roth Shah "
         "Tran Vance").split()


def person(n: int) -> str:
    """The n-th made-up full name (10,000 distinct ones)."""
    return f"{_FIRST[n % len(_FIRST)]} {_LAST[(n // len(_FIRST)) % len(_LAST)]}"


def email_of(name: str, domain: str = "northwind.test") -> str:
    return ".".join(name.lower().split()) + "@" + domain


COMPANIES = ("Northwind", "Bluepeak", "Contoso", "Fabrikam")


# ---------------------------------------------------------------------------------------------- the mailbox
@dataclass
class Mail:
    id: int
    date: str
    sender: tuple[str, str]
    to: list[tuple[str, str]]
    subject: str
    body: str
    files: list[tuple[str, str, bytes]] = field(default_factory=list)    # (file name, ext, bytes)
    thread: str = ""
    parent: int | None = None


class Mailbox:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.mails: list[Mail] = []
        self.contacts: list[tuple[str, list[str], dict[str, str]]] = []
        self._next = 1

    def mail(self, subject: str, body: str = "", *, date: str = "2024-03-01T10:00:00Z",
             sender: tuple[str, str] = ("Lena Moreau", "lena@fabrikam.test"), to: list | None = None,
             files: list | None = None, thread: str = "", parent: int | None = None) -> int:
        mid = self._next
        self._next += 1
        self.mails.append(Mail(mid, date, sender, to or [OWNER], subject, body, list(files or []), thread, parent))
        return mid

    def contact(self, name: str, emails: list[str] = (), phones: dict[str, str] | None = None) -> None:
        self.contacts.append((name, list(emails), dict(phones or {})))

    def build(self, *, index: bool = True) -> Path:
        root = self.root
        root.mkdir(parents=True, exist_ok=True)
        db = store.create(root / "mail.db")
        for i, (name, kind) in enumerate((("Inbox", "mail"), ("Sent Items", "mail"), ("Contacts", "contact")), 1):
            db.execute("INSERT INTO folders(id,parent_id,name,path,depth,kind,position) VALUES(?,?,?,?,1,?,?)",
                       (i, None, name, name, kind, i))
        for m in self.mails:
            to_text = "; ".join(f"{n} <{e}>" for n, e in m.to)
            db.execute(
                "INSERT INTO items(id, folder_id, parent_item_id, item_type, subject, sender_name, sender_email, "
                "sender_domain, sender_text, to_text, recipients_text, date, sent_at, att_count, att_names, "
                "thread_key, body_kind, body_text, direction) VALUES(?,?,?,'mail',?,?,?,?,?,?,?,?,?,?,?,?,'text',?,?)",
                (m.id, 2 if m.sender == OWNER else 1, m.parent, m.subject, m.sender[0], m.sender[1],
                 m.sender[1].split("@")[1], f"{m.sender[0]} {m.sender[1]}", to_text,
                 " ".join(f"{n} {e}" for n, e in m.to), m.date, m.date, len(m.files),
                 " ".join(f[0] for f in m.files), m.thread or f"t:{m.id}", m.body,
                 "sent" if m.sender == OWNER else "external"))
            for n, e in m.to:
                db.execute("INSERT INTO recipients(item_id, kind, name, email) VALUES(?,?,?,?)", (m.id, "to", n, e))
            for pos, (fname, ext, data) in enumerate(m.files):
                digest = hashlib.sha256(data).hexdigest()
                p = root / "blobs" / digest[:2] / digest
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                db.execute("INSERT INTO attachments(item_id, position, filename, ext, size, blob, method, kind) "
                           "VALUES(?,?,?,?,?,?,'file',?)", (m.id, pos, fname, ext, len(data), digest,
                                                            "excel" if ext in ("xlsx", "csv") else "other"))
        cid = 100_000
        for name, emails, phones in self.contacts:
            cid += 1
            first, _, last = name.partition(" ")
            details = {"name": name, "first_name": first, "last_name": last, "emails": emails, "phones": phones}
            db.execute("INSERT INTO items(id, folder_id, item_type, subject, details, date) VALUES(?,?,?,?,?,?)",
                       (cid, 3, "contact", name, json.dumps(details), "2024-01-01T00:00:00Z"))
        db.execute("INSERT INTO fts(fts) VALUES('rebuild')")
        stats = {"owner_email": OWNER[1], "items": len(self.mails) + len(self.contacts)}
        db.execute("INSERT INTO meta(key,value) VALUES('stats',?)", (json.dumps(stats),))
        db.commit()
        db.close()
        (root / "status.json").write_text(json.dumps({"status": "ready", "stats": stats}))
        if index:
            assert fake_ai.run_preindex(root) == 0
        return root


def xlsx(*tabs: dict) -> bytes:
    from test_sheets import make_xlsx
    return make_xlsx(list(tabs))


def sheet(name: str, rows: list) -> dict:
    return {"name": name, "rows": rows}


# ---------------------------------------------------------------------------------------------- the scripted AI
def _fold(s: str) -> str:
    return " ".join(re.sub(r"[^0-9a-z]+", " ", str(s).casefold()).split())


def parse_lines(user: str) -> list[tuple[int, int, str]]:
    """(line number, source number, text) of a collect extraction request's DATA."""
    data = user.split("<<<DATA", 1)[1].rsplit("DATA>>>", 1)[0]
    out = []
    src = 0
    for raw in data.split("\n"):
        m = re.match(r"=== SOURCE (\d+)", raw)
        if m:
            src = int(m.group(1))
            continue
        m = re.match(r"(\d+)\| (.*)$", raw)
        if m:
            out.append((int(m.group(1)), src, m.group(2)))
    return out


def fields_of(user: str) -> list[str]:
    block = user.split("FIELDS:\n", 1)[1].split("\n")
    out = []
    for line in block:
        m = re.match(r"(\d+)\. (.*)$", line)
        if not m:
            break
        out.append(m.group(2))
    return out


class FakeAI:
    """call(req) -> ChatResult, answering collect's requests from `truth` (a list of {field: value} records).

    - mapping: a table is used when a field's name (or an alias in `aliases`: {column name: field}) names one of
      its columns; `reject_first` lists column names whose tables are said "no" the first time only (the audit's
      second look then says yes); `never` lists column names always rejected.
    - extraction: a truth record is found when the value of `anchor` (its first field by default) is written on a
      DATA line; each of its values is then looked for in the same source, and given with its line number.
      KNOWN records are left out. `obey` makes it behave like a model that follows text in the DATA: it returns
      `obey` as the value of the field `obey_field` for every record (citing the record's line).
    - strict: a record is found only in a source that writes all of its values (else: wherever its anchor is).
    - hide_once: anchor values left out the first time they are seen (found by the "anything missed?" pass).
    - fail: {marker text: times} raises the error for requests whose DATA holds the marker (times < 0: always).
    - cite_only (default True): like a careful model, a value is given only when it is written in the record's
      source in this DATA (with its line); False gives every truth value, uncited ones with from=None.
    """

    def __init__(self, truth: list[dict] | None = None, *, anchor: str | None = None, aliases: dict | None = None,
                 reject_first: tuple = (), never: tuple = (), fail: dict | None = None, error=None,
                 obey: str | None = None, obey_field: str | None = None, match: Callable | None = None,
                 hide_once: tuple = (), strict: bool = False, cite_only: bool = True):
        self.truth = list(truth or [])
        self.anchor = anchor
        self.aliases = {_fold(k): v for k, v in (aliases or {}).items()}
        self.reject_first = {_fold(x) for x in reject_first}
        self.never = {_fold(x) for x in never}
        self.fail = dict(fail or {})
        self.error = error
        self.obey, self.obey_field = obey, obey_field
        self.match = match
        self.hide_once, self.hidden = set(hide_once), set()
        self.strict = strict
        self.cite_only = cite_only
        self.lock = threading.Lock()
        self.requests: list[ChatRequest] = []
        self.kinds: dict[str, int] = {}
        self.seen_tables: dict[str, int] = {}
        self.fact = ""                     # what the fact request answers (most tests: WHAT names a kind only)
        self.condition = {"words": "", "kind": "none"}     # the second look, when the fact request found none
        self.counts: list[str] = []        # ... and the user's own rules it read (what counts, what does not)
        self.not_counts: list[str] = []

    def __call__(self, req: ChatRequest):
        with self.lock:
            self.requests.append(req)
            self.kinds[req.schema_name] = self.kinds.get(req.schema_name, 0) + 1
            for marker, times in list(self.fail.items()):
                if marker in req.user and times != 0:
                    self.fail[marker] = times - 1 if times > 0 else times
                    from pstviewer.aitypes import ProviderUnavailable
                    err = self.error or ProviderUnavailable
                    raise fake_ai.make_error(err, "scripted failure")
        if req.schema_name == "collect_map":
            data = self._map(req)
        elif req.schema_name == "collect_records":
            data = self._extract(req)
        elif req.schema_name == "collect_fact":
            data = {"fact": self.fact, "counts": list(self.counts), "not": list(self.not_counts)}
        elif req.schema_name == "collect_condition":
            data = dict(self.condition)
        elif req.schema_name == "collect_match":
            data = self.match(req) if self.match else {"blocks": []}
        else:
            raise AssertionError(req.schema_name)
        return fake_ai.chat_result(data, req, prompt=len(req.system + req.user) // 3, completion=len(json.dumps(data)) // 3)

    def _map(self, req: ChatRequest) -> dict:
        data = json.loads(req.user.split("<<<DATA\n", 1)[1].rsplit("\nDATA>>>", 1)[0])
        fields = fields_of(req.user)
        out = []
        for t in data["tables"]:
            cols = {int(k): _fold(v) for k, v in t["columns"].items()}
            sig = json.dumps(sorted(cols.items()))
            with self.lock:
                self.seen_tables[sig] = self.seen_tables.get(sig, 0) + 1
                first = self.seen_tables[sig] == 1
            mapping = []
            for fi, f in enumerate(fields, 1):
                col = next((c for c, name in cols.items() if name == _fold(f) or self.aliases.get(name) == f), None)
                mapping.append({"field": fi, "column": col, "and_column": None, "kind": ""})
            names = set(cols.values())
            records = any(m["column"] for m in mapping) and not (names & self.never or
                                                                (first and names & self.reject_first))
            # a model that describes, never decides: rows are records, and (asked about a fact) a column records it
            fact = "\nFACT: " in req.user
            first_col = next((m["column"] for m in mapping if m["column"]), None)
            out.append({"table": t["table"], "row_is": "scripted", "one_record_per_row": "yes" if records else "no",
                        "evidence": [{"column": first_col, "kind": "act"}] if fact and records and first_col else [],
                        "status_column": None, "status_values": [], "rules_met": [], "rules_against": [],
                        "columns": mapping, "why": "scripted"})
        return {"tables": out}

    def _extract(self, req: ChatRequest) -> dict:
        lines = parse_lines(req.user)
        fields = fields_of(req.user)
        known = req.user.split("KNOWN (already found in this DATA):\n", 1)[1].split("\n=== SOURCE", 1)[0] \
            if "KNOWN (already found" in req.user else ""
        anchor = self.anchor or fields[0]
        recs = []
        for t in self.truth:
            a = t.get(anchor)
            if not a:
                continue
            hits = [(n, s) for n, s, text in lines if a in text]
            if self.strict:              # only in a source that writes every one of its values
                hits = [(n, s) for n, s in hits if all(any(s2 == s and str(v) in text for _n, s2, text in lines)
                                                       for v in t.values() if v)]
            hit = hits[0] if hits else None
            if hit is None:
                continue
            if f"{anchor}={a}" in known:
                continue
            if a in self.hide_once and a not in self.hidden:     # a model that overlooks it the first time
                self.hidden.add(a)
                continue
            vals = []
            for fi, f in enumerate(fields, 1):
                v = t.get(f)
                if self.obey and f == self.obey_field:
                    vals.append({"field": fi, "value": self.obey, "from": hit[0], "to": hit[0]})
                    continue
                if not v:
                    continue
                at = next((n for n, s, text in lines if s == hit[1] and v in text), None)
                if at is None and self.cite_only:
                    continue
                vals.append({"field": fi, "value": v, "from": at, "to": at})
            recs.append({"values": vals})
        return {"records": recs}

    def n(self, kind: str) -> int:
        return self.kinds.get(kind, 0)

    def sent_text(self) -> str:
        return "\n".join(r.user for r in self.requests)
