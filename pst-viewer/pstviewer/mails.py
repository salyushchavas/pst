"""Lists of emails, counted and listed straight from the mailbox with no AI: "how many emails did we send to
rhea@bluepeak.com, list them", "emails from Bob about the invoice in March".

"We" is the mailbox's owner: an email counts as sent by us when the owner sent it (items.direction) or when it
sits in a Sent folder (an owner known only by an Exchange address has no sender_email)."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date, timedelta

from . import funnel, indexdb, people, search
from .askstore import ItemMeta, Plan, Row
from .search import _fts_term
from .textutil import email_day, loose, name_key, name_tokens

log = logging.getLogger("pstviewer.ask")

MAX_MAILS = 20_000            # rows kept (newest first); the count is still the whole count
SENT_FOLDER_NAMES = ("sent items", "sent mail", "sent", "sent messages", "gesendete elemente", "éléments envoyés",
                     "elementos enviados", "posta inviata", "verzonden items")
_BASE = ("i.parent_item_id IS NULL AND i.dup_of IS NULL "
         "AND i.item_type IN ('mail', 'post', 'meeting', 'report')")
_CHUNK = 500

MAIL_COLUMNS = (
    ("date", "Date", "email_date", False),
    ("direction", "Sent or received", "direction", False),
    ("from", "From", "from", False),
    ("to", "To", "to", False),
    ("subject", "Subject", "subject", False),
    ("attachments", "Attachments", "attachments", False),
    ("cc", "Cc", "cc", True),
    ("folder", "Folder", "folder", True),
)


def mail_columns() -> list[dict]:
    return [{"key": k, "label": label, "field": field, "hidden": hidden} for k, label, field, hidden in MAIL_COLUMNS]


class MailboxDates(dict):
    """mailbox_dates' answer: the dates as a plain dict (kept as they are), and `known`, who is in this mailbox
    (is_known), for askplan.quick_route while the mailbox is open ("did we send invoices": no one is called that,
    so it is what was sent; "did we send rhea": Rhea). Never kept: only the dates are saved."""
    known = None


def mailbox_dates(conn) -> dict:
    """The mailbox's first and last day, which is all rule_dates needs to read "in March" as this mailbox's."""
    r = conn.execute(f"SELECT MIN(substr(i.date, 1, 10)), MAX(substr(i.date, 1, 10)) FROM items i "
                     f"WHERE {_BASE} AND i.date <> ''").fetchone()
    out = MailboxDates({"date_from": r[0], "date_to": r[1]} if r and r[0] else {})
    out.known = lambda name: is_known(conn, name)
    return out


def plan_for(request: str, conn, today: date) -> Plan | None:
    """The mail-list plan of a question (None when it is not one), its dates read against this mailbox."""
    from . import askplan
    # read as quick_route read it, with who is here ("did we send rhea": Rhea); never less than the text alone reads
    found = askplan.mails_request(request, known=lambda name: is_known(conn, name)) or askplan.mails_request(request)
    if found is None:
        return None
    return askplan.mails_plan_for(request, found, today=today, stats=mailbox_dates(conn))


def _sent_sql(conn) -> str:
    ids = [r[0] for r in conn.execute(
        f"SELECT id FROM folders WHERE lower(name) IN ({','.join('?' * len(SENT_FOLDER_NAMES))})", SENT_FOLDER_NAMES)]
    folders = f" OR i.folder_id IN ({','.join(str(int(i)) for i in ids)})" if ids else ""
    return f"(i.direction = 'sent'{folders})"


def _who(conn, person: str) -> tuple[dict | None, list[int], list[dict]]:
    """(the person or company, their person ids, others with the same name) for a name or an address. A name
    shown with its address ("Rhea Castellan <rhea@x.com>", as a list keeps its person) is that address."""
    shown = re.search(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", person or "")
    if shown:
        person = shown.group(0)
    matches = funnel.resolve_person(conn, person)
    if matches:
        who = matches[0]
        return who, people._person_ids(conn, who)[0], matches[1:6]
    # Not a person: a company, by the first part of its domain ("northwind" -> northwindbank.com)
    key = loose(person)
    if len(key) >= 4 and "@" not in person:
        own = indexdb.owner(conn).get("domain") or ""
        rows = conn.execute("SELECT pid, domain FROM ix.people WHERE kind IN ('internal', 'external') AND domain <> ? "
                            "AND replace(replace(lower(domain), '-', ''), '.', '') LIKE ?", (own, key + "%")).fetchall()
        domains = sorted({r[1] for r in rows})
        if rows and len(domains) <= 3:
            return {"name": person, "email": "", "domain": ", ".join(domains)}, [r[0] for r in rows], []
    return None, [], []


def _name_word_group(conn, person: str, who: dict | None, also: list[dict]) -> list[dict]:
    """Everyone whose name holds the word(s) typed, when that is more than one name and the words are not
    someone's whole name (is_known gives None): "bench" for Bench Partner 01 to 21 and Kestrel Bench Sales,
    "desk" for 30 Vendor Desks. [{"name", "email", "pids"}], most emails first; [] for one person."""
    if not who or "@" in (person or "") or (who.get("domain") and not who.get("email")):
        return []
    if not any(name_key(o.get("name") or "") != name_key(who.get("name") or "") for o in also):
        return []                       # one name ("castellan": Rhea Castellan, by any of her addresses)
    if is_known(conn, person) is not None:
        return []
    typed = set(name_tokens(person))
    if not typed:
        return []
    me = (indexdb.owner(conn).get("email") or "").lower()
    groups: dict[str, dict] = {}
    rows = conn.execute("SELECT pid, name, email, name_key, n_from + n_to FROM ix.people WHERE kind NOT IN ('role') "
                        "AND name_key LIKE ? ORDER BY n_from + n_to DESC, name_key, pid",
                        (f"%{sorted(typed)[0]}%",))
    for pid, name, email, key, _n in rows:
        if not typed <= set((key or "").split()) or (me and (email or "").lower() == me):
            continue
        g = groups.setdefault(key, {"name": name or "", "email": email or "", "pids": []})
        g["pids"].append(pid)
    return list(groups.values()) if len(groups) > 1 else []


def is_known(conn, name: str) -> bool | None:
    """Is `name` someone in this mailbox (a person, an address, or a company by its domain)? None when it is
    only a word of longer names that may be a word to find instead ("bench" in "Bench Partner 01" and 19 more,
    "sales" in "Kestrel Bench Sales", "tech" in "Tech Hiring Digest"): the AI tells which. A first name that
    starts its address ("ben" for Ben Achterberg <ben@...>) is the person."""
    try:
        who, _pids, also = _who(conn, name)
    except sqlite3.Error:
        return True                     # cannot tell: read as a name, as before
    if who is None:
        return False
    if "@" in name or (who.get("domain") and not who.get("email")):
        return True                     # an address, or a company by its domain ("bluepeak")
    typed, full = name_tokens(name), name_tokens(who.get("name") or "")
    if not typed or sorted(typed) == sorted(full):
        return True                     # the whole name, in any order
    if any(name_key(o.get("name") or "") != name_key(who.get("name") or "") for o in also):
        return None                     # a word of several people's names
    local = [w for w in re.split(r"[^a-z]+", (who.get("email") or "").split("@")[0].lower()) if w]
    return True if typed[0] == (full or [""])[0] and typed[0] in local else None


def _terms(words: list[str]) -> str | None:
    """An FTS expression: every word must appear (subject, body, people, attachment names). Each word is searched
    as that whole word and its own forms (_forms), never as the start of longer words ("ben" is not "bench" or
    "Benhamou", "sales" not "salesforce"); a phrase typed in quotes ("start date") is those words together."""
    out = []
    for w in words:
        typed = w.strip()
        if " " in typed or not typed.isalpha():
            t = _fts_term(typed, phrase=True)       # "start date", "c#", "part-time": exactly as typed
        else:
            t = " OR ".join(a for a in (_fts_term(f, phrase=True) for f in _forms(typed)) if a) or None
            t = f"({t})" if t and " OR " in t else t
        if t:
            out.append(t)
    return " AND ".join(out) or None


def _forms(word: str) -> list[str]:
    """The whole words one word to find is searched as: the word, its plural or singular ("invoices" finds
    "invoice"), and for a word of funnel._PREFIX_MIN letters or more its other forms as funnel spells them
    ("interview": interviews, interviewed, interviewing). A shorter word is the word and its plural only: "bill"
    is not "billing", "man" not "manned", "time" not "timing" (as a short name is, funnel._word_forms)."""
    w = word.casefold()
    if len(w) < 3:
        return [w]
    spellings, stems = funnel._singulars(w)
    if spellings:
        forms = [w, *spellings]
        for s in stems:
            if len(s) >= funnel._PREFIX_MIN:
                forms += funnel._inflections(s, agent=True)      # "submits" -> submit, submitted, submitting
        return list(dict.fromkeys(forms))
    if len(w) < funnel._PREFIX_MIN:
        return [w, funnel._plural(w)]
    return list(dict.fromkeys([w, *funnel._inflections(w, agent=True)]))


def mail_rows(conn, plan: Plan, *, tz_min: int = 0, within: list[int] | None = None, typo: bool = True) -> dict:
    """The emails a mail-list plan asks for, newest first. Returns {"rows": [Row], "metas": [ItemMeta],
    "count", "who", "also_found", "not_found", "cut", "owner", "owner_named", "owner_to", "exact", "addresses",
    "namesakes", "first_day", "did_you_mean", "several"}; row ids are set by the caller. Emails from the owner
    are read as the ones we sent, emails to the owner as the ones we received (the plan is changed to say so).
    Only the newest MAX_MAILS rows are read into memory; the count is a separate COUNT(*). within: only these
    emails (ids): the ones a changed list showed, which "how many of those are from 2024" was typed after."""
    sent = _sent_sql(conn)
    who, pids, also, not_found, owner_named, owner_to = None, [], [], None, "", ""
    as_word, exact, namesakes, did_you_mean, group = "", "", [], None, []
    to_email, own_to = "", False
    if plan.person:
        who, pids, also = _who(conn, plan.person)
        group = _name_word_group(conn, plan.person, who, also) if pids else []
        if group:
            # "emails from bench": a word of 22 people's names (Bench Partner 01 ... and Kestrel Bench Sales), never
            # the first of them: everyone's emails are listed, and the answer says so
            who, also = None, []
            pids = sorted({p for g in group for p in g["pids"]})
        if not pids:
            # nobody found: never shown as if someone were ("With: Priya Sharma <...>" over "no one called...")
            who = None
            not_found = plan.person
            if "@" not in plan.person and re.fullmatch(r"[A-Za-z][A-Za-z' -]*", plan.person.strip()):
                # "did we send felix": no one called felix sent or got an email here, but emails may name
                # them (a candidate): the emails that mention the name are listed, and the answer says so
                as_word = plan.person.strip()
            did_you_mean = _close_person(conn, plan.person)
        elif group:
            pass
        elif plan.direction == "received" and _is_owner(conn, who):
            # "emails from dana", "did dana send the invoice" when Dana owns this mailbox: never "none received
            # from Dana", but the emails we sent (the plan is changed to say so, as it is saved and shown)
            owner_named = who_text({"who": who}, plan)
            plan.direction, plan.person = "sent", None
            who, pids, also = None, [], []
        elif plan.direction == "sent" and _is_owner(conn, who):
            # "emails to dana", Dana owning this mailbox: the ones we received that have her address among the
            # recipients (never one sent only to jobs@ at her company), said so
            owner_to = who.get("name") or who.get("email") or plan.person
            to_email = (indexdb.owner(conn).get("email") or who.get("email") or "").lower()
            plan.direction, plan.person = "received", None
            who, pids, also = None, [], []
        else:
            exact = _exact_address(plan.person)
            if exact:
                # "emails from r.castellan@bluepeak.test": that address only, never every address of the person
                only = [pid for pid, email in _emails_of(conn, pids) if email == exact]
                pids, exact = (only, exact) if only else (pids, "")
            else:
                # "emails from owen", two different people called Owen Partridge: both are listed, and said so
                namesakes, also = _namesakes(conn, who, pids, also)
                for o in namesakes:
                    pids = sorted(set(pids) | set(o["pids"]))
            # "emails to jobs@acmetalent.test": an address at this mailbox's own domain that we never sent to (a
            # shared inbox of ours, as the owner's own address is): the emails we received addressed to it, said
            # so, never "none we sent" ("did we email marcus", a colleague we write to: the ones we sent)
            own_to = plan.direction == "sent" and not namesakes and _at_own_domain(conn, who) and \
                not _count(conn, *_conditions(conn, plan, pids, "", sent, 0, bare=True))
    _day_function(conn)
    found: list[sqlite3.Row] = []
    count = 0
    addresses: list[tuple[str, int]] = []
    if not_found is None or as_word:
        where, args = _conditions(conn, plan, pids, as_word, sent, tz_min, to_email=to_email,
                                  way="received" if own_to else None)
        if within is not None:
            where.append("i.id IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(sorted({int(i) for i in within})))
        try:
            count = _count(conn, where, args)
            found = _select(conn, where, args, sent, limit=MAX_MAILS)
            if namesakes:
                groups = [(who, sorted(set(pids) - {p for o in namesakes for p in o["pids"]}))]
                groups += [(o, o["pids"]) for o in namesakes]
                namesakes = [{"name": (g.get("name") or ""), "email": (g.get("email") or ""),
                              "count": _count(conn, *_conditions(conn, plan, gp, as_word, sent, tz_min))}
                             for g, gp in groups]
            elif pids and not exact and (who or {}).get("email"):
                addresses = _address_counts(conn, plan, pids, as_word, sent, tz_min, (who or {}).get("email"))
        except sqlite3.OperationalError as e:        # a search expression FTS cannot read
            log.info("mail list search failed: %s", type(e).__name__)
            found, count, addresses = [], 0, []
            namesakes = [{"name": o.get("name") or "", "email": o.get("email") or "", "count": 0}
                         for o in ([who] if who else []) + namesakes] if namesakes else []
    # one person known by several addresses: kept by name for the changes after it (an address would be that
    # address only)
    several = bool(pids and not exact and not namesakes and (who or {}).get("email") and (who or {}).get("name")
                   and len({e for _p, e in _emails_of(conn, pids) if e}) > 1)
    if not count and did_you_mean and typo:
        # "emails from tarq": no one is called that and no email names it, but one person's first name is one or
        # two letters from it (Tariq): theirs are listed, and the answer says so (the plan too, as it is saved)
        typed = plan.person
        plan.person = did_you_mean.get("email") or did_you_mean.get("name") or typed
        again = mail_rows(conn, plan, tz_min=tz_min, within=within, typo=False)
        if again.get("who") and again.get("count"):
            again["typo_of"] = typed
            return again
        plan.person = typed
    picked = [(r, email_day(r["date"], tz_min)) for r in found]
    rows, metas = _rows(conn, picked)
    owner = indexdb.owner(conn).get("email") or ""
    return {"rows": rows, "metas": metas, "count": count, "who": who, "also_found": also, "not_found": not_found,
            "cut": count > len(picked), "owner": owner, "owner_named": owner_named, "owner_to": owner_to,
            "as_word": as_word, "exact": exact, "addresses": [a for a, n in addresses if n],
            "namesakes": namesakes, "first_day": (mailbox_dates(conn) or {}).get("date_from") or "",
            "did_you_mean": did_you_mean, "several": several, "to_email": to_email, "own_to": own_to,
            "within": within is not None,
            "group": [{"name": g["name"], "email": g["email"]} for g in group]}


def _conditions(conn, plan: Plan, pids: list[int], as_word: str, sent: str, tz_min: int, *, to_email: str = "",
                way: str | None = None, bare: bool = False) -> tuple[list[str], list]:
    """The WHERE of a mail list: who, which way, the user's days (each email's own day, in SQL), the words.
    to_email: only emails with that address among the recipients. way: which way, when it is not the plan's
    (the person stays a recipient: "emails to jobs@<our domain>", the ones we received). bare: who and which
    way only (no days, no words)."""
    where, args = [_BASE], []
    if pids:
        marks = ",".join("?" * len(pids))
        role = {"sent": " AND role IN ('to', 'cc', 'bcc')", "received": " AND role = 'from'"}.get(plan.direction, "")
        where.append(f"i.id IN (SELECT item_id FROM ix.person_items WHERE pid IN ({marks}){role})")
        args += pids
    if to_email:
        where.append("i.id IN (SELECT item_id FROM recipients WHERE lower(email) = ?)")
        args.append(to_email)
    way = way or plan.direction
    if way == "sent":
        where.append(sent)
    elif way == "received":
        where.append(f"NOT {sent}")
    if bare:
        return where, args
    # Days are the user's: a day wider on each side in UTC (which the date index reads), then each email's own day
    if plan.date_from:
        where.append("i.date >= ?")
        args.append((date.fromisoformat(plan.date_from) - timedelta(days=1)).isoformat())
        where.append("ask_day(i.date, ?) >= ?")
        args += [int(tz_min or 0), plan.date_from]
    if plan.date_to:
        where.append("i.date < ?")
        args.append((date.fromisoformat(plan.date_to) + timedelta(days=2)).isoformat())
        where.append("ask_day(i.date, ?) <> '' AND ask_day(i.date, ?) <= ?")
        args += [int(tz_min or 0), int(tz_min or 0), plan.date_to]
    expr = _terms([*(plan.extra_terms or []), *([as_word] if as_word else [])])
    if expr:
        where.append("i.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
        args.append(expr)
    if getattr(plan, "search", ""):
        # the AI's search-box query for the question, run as the search box runs it
        try:
            clause, more = search.ask_clause(plan.search, has_index=True, db=conn)
        except search.SearchError:
            clause, more = "", []
        if clause:
            where.append(clause)
            args += more
    return where, args


def _day_function(conn) -> None:
    """ask_day(date, tz_min): an email's own day for the user (textutil.email_day), for the WHERE above."""
    conn.create_function("ask_day", 2, lambda iso, tz: email_day(iso, int(tz or 0)), deterministic=True)


def _count(conn, where: list[str], args: list) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM items i WHERE {' AND '.join(where)}", args).fetchone()[0])


def _exact_address(person: str | None) -> str:
    """The address, when an address was given as the person: typed alone ("r.castellan@bluepeak.test"), or a
    name shown with its address ("Rhea Castellan <r.castellan@...>", as a list keeps it and as a question built
    from a list writes it, which the rules read back as the address). "" for a name."""
    text = (person or "").strip()
    m = re.fullmatch(r"(?:[^<>@]*<)?\s*([\w.+'-]+@[\w-]+(?:\.[\w-]+)+)\s*>?", text)
    return m.group(1).lower() if m else ""


def _emails_of(conn, pids: list[int]) -> list[tuple[int, str]]:
    if not pids:
        return []
    marks = ",".join("?" * len(pids))
    return [(r[0], (r[1] or "").lower()) for r in
            conn.execute(f"SELECT pid, email FROM ix.people WHERE pid IN ({marks}) ORDER BY pid", list(pids))]


def _namesakes(conn, who: dict | None, pids: list[int], also: list[dict]) -> tuple[list[dict], list[dict]]:
    """(other people with the very same full name, each with their own person ids; the rest of also). The same
    name at the same company is already one person (people._person_ids); these are different people."""
    key = name_key((who or {}).get("name") or "")
    if not key or " " not in key or (who or {}).get("domain") and not (who or {}).get("email"):
        return [], also
    out, rest, mine = [], [], set(pids)
    for o in also:
        if o.get("pid") is not None and name_key(o.get("name") or "") == key:
            theirs = [p for p in people._person_ids(conn, o)[0] if p not in mine]
            if theirs:
                out.append({**o, "pids": theirs})
                mine |= set(theirs)
                continue
        rest.append(o)
    return out, rest


def _address_counts(conn, plan: Plan, pids: list[int], as_word: str, sent: str, tz_min: int,
                    first: str | None) -> list[tuple[str, int]]:
    """[(address, emails listed)] of one person known by more than one address, theirs first; [] for one."""
    by_email: dict[str, list[int]] = {}
    for pid, email in _emails_of(conn, pids):
        if email:
            by_email.setdefault(email, []).append(pid)
    if len(by_email) < 2 or len(by_email) > 6:
        return []
    out = [(e, _count(conn, *_conditions(conn, plan, ps, as_word, sent, tz_min))) for e, ps in by_email.items()]
    first = (first or "").lower()
    out.sort(key=lambda x: (x[0] != first, -x[1], x[0]))
    return out if sum(1 for _e, n in out if n) > 1 else []


def _distance(a: str, b: str, most: int) -> int:
    """Edit distance of two short words, or most + 1 once it is larger than most."""
    if abs(len(a) - len(b)) > most:
        return most + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > most:
            return most + 1
        prev = cur
    return prev[-1]


def _close_person(conn, typed: str | None) -> dict | None:
    """The one person in this mailbox whose first name is a likely typo of the single word typed ("tarq":
    Tariq), or None (no one, or more than one)."""
    words = name_tokens(typed or "")
    if len(words) != 1 or "@" in (typed or "") or len(words[0]) < 3 or not words[0].isalpha():
        return None
    word = words[0]
    most = min(2, len(word) // 2)
    found: dict[str, dict] = {}
    try:
        rows = conn.execute("SELECT name, email FROM ix.people WHERE kind NOT IN ('role', 'owner') "
                            "AND name <> '' ORDER BY n_from + n_to DESC")
        for name, email in rows:
            tokens = name_tokens(name or "")
            if not tokens or tokens[0] == word or _distance(word, tokens[0], most) > most:
                continue
            found.setdefault(name_key(name), {"name": name, "email": email or ""})
            if len(found) > 1:
                return None
    except sqlite3.Error:
        return None
    return next(iter(found.values()), None)


def _at_own_domain(conn, who: dict | None) -> bool:
    """Is this someone's address at the mailbox owner's own domain (jobs@acmetalent.test for dana@acmetalent.test)?"""
    domain = (indexdb.owner(conn).get("domain") or "").lower()
    email = ((who or {}).get("email") or "").lower()
    return bool(domain and email.endswith("@" + domain))


def _is_owner(conn, who: dict | None) -> bool:
    """Is this person the mailbox's owner (whose emails are the ones we sent)?"""
    me = indexdb.owner(conn)
    email = ((who or {}).get("email") or "").lower()
    if email:
        return email == (me.get("email") or "").lower()
    names = {name_key(n) for n in me.get("names") or [] if isinstance(n, str)} - {""}
    return bool(names) and name_key((who or {}).get("name") or "") in names


def _select(conn, where: list[str], args: list, sent: str, *, limit: int | None = None) -> list[sqlite3.Row]:
    cut = f" LIMIT {int(limit)}" if limit else ""
    return conn.execute(
        f"""SELECT i.id, i.date, i.sender_name, i.sender_email, i.to_text, i.cc_text, i.subject,
                   fo.path AS folder, CASE WHEN {sent} THEN 1 ELSE 0 END AS mine
            FROM items i LEFT JOIN folders fo ON fo.id = i.folder_id
            WHERE {' AND '.join(where)} ORDER BY i.date DESC, i.id DESC{cut}""", args).fetchall()


def rows_for_items(conn, item_ids: list[int], *, tz_min: int = 0) -> tuple[list[Row], list[ItemMeta]]:
    """Mail-list rows for these emails (the ones a written answer quotes), newest first."""
    ids = sorted({int(i) for i in item_ids if i is not None})
    if not ids:
        return [], []
    # the newest MAX_MAILS (by date, as the list is shown), never the lowest ids
    found = _select(conn, ["i.id IN (SELECT value FROM json_each(?))"], [json.dumps(ids)], _sent_sql(conn),
                    limit=MAX_MAILS)
    return _rows(conn, [(r, email_day(r["date"], tz_min)) for r in found])


def _rows(conn, picked: list[tuple[sqlite3.Row, str]]) -> tuple[list[Row], list[ItemMeta]]:
    atts = _attachments(conn, [r["id"] for r, _ in picked])
    rows: list[Row] = []
    for r, day in picked:
        src = [{"item_id": r["id"]}]
        names = atts.get(r["id"], [])
        cells = {
            "date": people._cell(day, day or None, src),
            "direction": people._cell("Sent" if r["mine"] else "Received", "sent" if r["mine"] else "received", src),
            "from": people._cell(people._addr(r["sender_name"], r["sender_email"]), None, src),
            "to": people._cell(_short(r["to_text"]), None, src),
            "subject": people._cell((r["subject"] or "").strip() or "(no subject)", None, src),
            "attachments": people._cell("; ".join(names), len(names), src) if names
            else {"v": "", "norm": 0, "src": src, "also": [], "flag": "ok"},
            "cc": people._cell(_short(r["cc_text"]), None, src),
            "folder": people._cell(r["folder"] or "", None, src),
        }
        rows.append(Row(row_id=0, row_key=f"mail:{r['id']}", anchored=True, info={"kind": "mails", "cells": cells}))
    return rows, people.item_metas(conn, [r["id"] for r, _ in picked])


def _short(text: str | None, limit: int = 400) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _attachments(conn, ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        for item_id, name in conn.execute(f"SELECT item_id, filename FROM attachments WHERE inline = 0 AND "
                                          f"item_id IN ({marks}) ORDER BY item_id, position", chunk):
            if name:
                out.setdefault(item_id, []).append(name)
    return out


# --------------------------------------------------------------------------------------------- words

def who_text(info: dict, plan: Plan) -> str:
    """"Rhea Castellan <rhea@bluepeak.com>", "Northwind (northwindbank.com)", or the words typed."""
    who = info.get("who") or {}
    name, email = who.get("name") or "", who.get("email") or ""
    if who.get("domain") and not email:
        return f"{name} ({who['domain']})"
    if name and email:
        return f"{name} <{email}>"
    return name or email or (plan.person or "")


def shown_dates(plan: Plan, first_day: str = "") -> tuple[str | None, str | None]:
    """(from, to) as the answer shows them. A start that only the mailbox's reach set (a year before its first
    email: "in 2022" read as from 2022-01-09) is never shown as if the question had asked it: no email is that
    old, so the year's first day (or no start) lists the same emails."""
    d1, d2 = plan.date_from, plan.date_to
    if d1 and first_day and d1[5:] != "01-01":
        from . import askplan
        try:
            reach = askplan._shift_year(date.fromisoformat(first_day[:10]), -1).isoformat()
        except ValueError:
            reach = ""
        if d1 == reach:
            d1 = d1[:4] + "-01-01" if d2 and d2[:4] == d1[:4] and d2[5:] == "12-31" else None
    return d1, d2


def _when(plan: Plan, first_day: str = "") -> str:
    """" on 2024-03-05", " in 2022", " from 2024-03-01 to 2024-03-31", " since ...", " until ..." or ""."""
    d1, d2 = shown_dates(plan, first_day)
    if d1 and d2 and d1[:4] == d2[:4] and d1[5:] == "01-01" and d2[5:] == "12-31":
        return f" in {d1[:4]}"
    if d1 and d2 and d1 == d2:
        return f" on {d1}"
    if d1 and d2:
        return f" from {d1} to {d2}"
    if d1:
        return f" since {d1}"
    if d2:
        return f" until {d2}"
    return ""


def _shown_who(info: dict, plan: Plan) -> str:
    """who_text, with every address counted when one person has more than one ("Rhea Castellan
    (rhea@bluepeak.test, r.castellan@bluepeak.test)")."""
    who = info.get("who") or {}
    addresses = info.get("addresses") or []
    if len(info.get("namesakes") or []) > 1 and who.get("name"):
        return who["name"]                  # more than one person by that name: _also_called says which
    if len(addresses) > 1 and who.get("name"):
        return f"{who['name']} ({', '.join(addresses)})"
    return who_text(info, plan)


def _also_called(info: dict, plan: Plan) -> str:
    """"2 people are called Owen Partridge: 7 emails from owen@bluepeak.test and 6 from
    opartridge@larkspurtech.test. Both are listed; the From column shows which." or ""."""
    same = info.get("namesakes") or []
    if len(same) < 2:
        return ""
    if not sum(int(o.get("count") or 0) for o in same):
        found = ", ".join(o.get("email") or o.get("name") or "" for o in same)
        return f" {len(same)} people are called {same[0].get('name') or ''} ({found}); all were checked."
    word = {"sent": "to", "received": "from"}.get(plan.direction, "with")
    column = {"sent": "To", "received": "From"}.get(plan.direction, "From and To")
    parts = []
    for k, o in enumerate(same):
        n = int(o.get("count") or 0)
        where = o.get("email") or o.get("name") or ""
        what = ("none" if not n else f"{n:,}") if k else f"{n:,} {'email' if n == 1 else 'emails'}"
        parts.append(f"{what} {word} {where}")
    listed = "Both are listed" if len(same) == 2 else f"All {len(same)} are listed"
    joined = ", ".join(parts[:-1]) + " and " + parts[-1]
    return (f" {len(same)} people are called {same[0].get('name') or ''}: {joined}. "
            f"{listed}; the {column} column shows which.")


# What a search-box condition adds to a list of emails, said in words (r4-product-4): (said, said when negated)
_IS_SAID = {"unanswered": ("that we have not replied to", "that we have replied to"),
            "awaiting": ("still waiting for a reply", "that got a reply"),
            "unread": ("that are unread", "that were read"), "read": ("that were read", "that are unread"),
            "flagged": ("that are flagged", "that are not flagged"),
            "important": ("marked important", "not marked important"),
            "encrypted": ("that are encrypted", "that are not encrypted")}
_SEARCH_TOKEN = re.compile(r'(-?)(?:([a-zA-Z]+):)?(?:"([^"]*)"|(\S+))')
_FIELD_GROUP = re.compile(r'(?i)(-?)\b([a-z]+):\(([^()]*)\)')


def _search_said(plan: Plan) -> tuple[list[str], str, list[str], str]:
    """The AI's search-box query of a list (plan.search), in words: (conditions: "that we have not replied to",
    "with attachments", "with “invoice” in the subject"; its dates when the plan has none; the words it looks
    for; what it cannot say in words, kept as typed for "(searched: …)"). The person, the direction and the plan's
    own dates are said elsewhere: a from:/to: of the person, or dates the plan holds, are not said twice."""
    q = " ".join(str(getattr(plan, "search", "") or "").split())
    if not q:
        return [], "", [], ""
    # from:(a OR b) -> from:a OR from:b (the Gmail habit); bare parentheses only group
    q = _FIELD_GROUP.sub(lambda m: " ".join(w if w.upper() == "OR" else f"{m.group(1)}{m.group(2)}:{w}"
                                            for w in m.group(3).split()), q)
    q = re.sub(r"(?<![\w:])\(|\)(?!\w)", " ", q)
    person = " ".join(str(plan.person or "").casefold().split())
    have_dates = bool(plan.date_from or plan.date_to)
    items: list[tuple[str, bool, str, str]] = []          # (kind, negated, value, raw), "OR" between
    for m in _SEARCH_TOKEN.finditer(q):
        neg, fld, phrase, word = bool(m.group(1)), (m.group(2) or "").lower(), m.group(3), m.group(4)
        value = (phrase if phrase is not None else word or "").strip()
        if not fld and phrase is None and value == "OR":
            items.append(("OR", False, "", "OR"))
            continue
        items.append((fld, neg, value, m.group(0)))
    conds: list[str] = []
    words: list[str] = []
    after = before = year = ""
    left: list[str] = []
    k = 0
    while k < len(items):
        group = [items[k]]
        while k + 2 < len(items) and items[k + 1][0] == "OR":
            group.append(items[k + 2])
            k += 2
        k += 1
        kinds = {g[0] for g in group}
        if "OR" in kinds:
            continue
        fld, neg, value = group[0][0], group[0][1], group[0][2]
        values = [g[2] for g in group]
        same = len(kinds) == 1 and len({g[1] for g in group}) == 1
        raw = " OR ".join(g[3] for g in group)
        if not same or not value:
            left.append(raw)
            continue
        either = " or ".join(values)
        if fld in ("from", "sender", "to") and len(group) == 1 and person and value.casefold().strip("<>") in person:
            continue                                     # the person, said already
        if fld in ("from", "sender"):
            conds.append(f"{'not ' if neg else ''}from {either}")
        elif fld == "to":
            conds.append(f"{'not ' if neg else ''}sent to {either}")
        elif fld in ("cc", "bcc"):
            conds.append(f"{'without' if neg else 'with'} {either} in {fld.capitalize()}")
        elif fld == "subject":
            conds.append(f"{'without' if neg else 'with'} " + " or ".join(f"“{v}”" for v in values) + " in the subject")
        elif fld in ("file", "attachment", "filename") and not neg:
            conds.append("with an attachment named " + " or ".join(f"“{v}”" for v in values))
        elif fld == "has" and len(group) == 1 and value.lower().startswith("attach"):
            conds.append("with no attachments" if neg else "with attachments")
        elif fld == "has" and len(group) == 1 and value.lower().rstrip("s") in ("resume", "tracker"):
            conds.append(f"{'without' if neg else 'with'} a {value.lower().rstrip('s')} attached")
        elif fld == "is" and len(group) == 1 and value.lower() in _IS_SAID:
            conds.append(_IS_SAID[value.lower()][1 if neg else 0])
        elif fld in ("after", "before", "year") and len(group) == 1 and not neg and \
                re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
            if fld == "after":
                after = value
            elif fld == "before":
                before = value
            elif len(value) == 4:
                year = value
            else:
                left.append(raw)
        elif fld == "skill" and not neg:
            conds.append("about " + either)
        elif fld == "in" and not neg and len(group) == 1 and value.lower() in ("attachments", "attachment"):
            words.insert(0, "\x00")                     # the words are looked for in the attachments
        elif fld in ("in", "folder") and not neg and len(group) == 1:
            conds.append(f"in the “{value}” folder")
        elif fld in ("", "body") and not neg:
            words.append(" or ".join(f"“{v}”" for v in values) if len(values) > 1 else values[0])
        elif fld in ("", "body") and neg and len(group) == 1:
            conds.append(f"that do not mention “{value}”")
        else:
            left.append(raw)
    dates = ""
    if not have_dates:
        last = ""
        if len(before) == 10:
            try:
                last = (date.fromisoformat(before) - timedelta(days=1)).isoformat()
            except ValueError:
                left.append(f"before:{before}")
        elif before:
            left.append(f"before:{before}")
        if after and last and after[:4] == last[:4] and after[4:] == "-01-01" and last[4:] == "-12-31":
            dates = f" in {after[:4]}"                  # a whole year, said as _when says one
        elif after and last:
            dates = f" from {after} to {last}"
        elif after:
            dates = f" since {after}"
        elif last:
            dates = f" until {last}"
        if year:
            dates += f" in {year}"
    return conds, dates, words, " ".join(left)


def _with_search(text: str, plan: Plan, when: str) -> str:
    """The list's sentence (up to its end) with what its search adds: "133 emails we received" -> "133 emails we
    received that we have not replied to"; what cannot be said in words, as searched."""
    conds, dates, words, left = _search_said(plan)
    if not when and dates:
        text += dates
    in_files = "\x00" in words
    mention = [f"“{t}”" for t in (plan.extra_terms or [])] + \
        [w if w.startswith("“") else f"“{w}”" for w in words
         if w != "\x00" and w.casefold() not in {str(t).casefold() for t in plan.extra_terms or []}]
    lead = "whose attachments mention " if in_files else "that mention "
    said = ([lead + " and ".join(mention)] if mention else ["with attachments"] if in_files else []) + conds
    if said:
        text += " " + ", ".join(said)
    if left:
        text += f" (searched: {left})"
    return text


def headline(info: dict, plan: Plan) -> str:
    """The answer in one sentence: "17 emails we sent to Rhea Castellan <rhea@…> from 2023-10-02 to 2024-05-08,
    about invoice." Dates stay ISO; the page shows them in the viewer's format."""
    text = _headline(info, plan)
    if info.get("typo_of"):
        text += f" No one in this mailbox is called {info['typo_of']}, so these are for the closest name."
    if info.get("within"):
        # "how many of those are from 2024" after the list was changed: of the emails it showed, said so
        text += " Only the emails shown in the list it was asked about, with the changes made there, were counted."
    return text


def _headline(info: dict, plan: Plan) -> str:
    when = _when(plan, info.get("first_day") or "")
    maybe = ""             # nothing is ever suggested: a likely typo is answered for in mail_rows, said so
    if info.get("as_word"):
        # no one by that name sent or got an email: the emails that mention it, said plainly
        word = info["as_word"]
        n = int(info.get("count") or 0)
        verb = {"sent": " we sent", "received": " we received"}.get(plan.direction, "")
        terms = " and ".join(f"“{t}”" for t in [*(plan.extra_terms or []), word])
        text = (f"No one called {word} sent or got an email in this mailbox.{maybe} "
                f"{n:,} {'email' if n == 1 else 'emails'}{verb} mention {terms}")
        return text + when + "."
    if info.get("not_found"):
        return f"No one called {info['not_found']} was found in this mailbox, so no emails were listed.{maybe}"
    n = int(info.get("count") or 0)
    noun = "email" if n == 1 else "emails"
    if info.get("owner_to"):
        # "emails to dana", Dana owning this mailbox: every email we received was sent to her
        text = _with_search(f"{n:,} {noun} sent to {info['owner_to']}{when}", plan, when)
        mine = f" that have {info['to_email']} among the recipients" if info.get("to_email") else ""
        text += f". {info['owner_to']} owns this mailbox, so these are the ones we received{mine}."
        if n == 0:
            return "I found no " + text[len("0 "):]
        if info.get("cut"):
            text += f" The newest {MAX_MAILS:,} are listed."
        return text
    who = _shown_who(info, plan)
    verb = {"sent": "we sent", "received": "we received"}.get(plan.direction, "")
    group = info.get("group") or []
    if group:
        # "emails from bench": everyone whose name has the word, said plainly, never one of them picked
        word = " ".join((plan.person or "").split())
        # (no one of them named first, as if the word were theirs: how many people, and the list shows who)
        side = {"sent": "to", "received": "from"}.get(plan.direction, "with")
        text = f"{n:,} {noun}" + (f" {verb}" if verb else "") + \
            f" {side} anyone whose name has the word “{word}” ({len(group):,} people){when}"
        text = _with_search(text, plan, when)
        listed = "All of them were checked." if n == 0 else {
            "sent": "The To column shows who each one went to.",
            "received": "The From column shows who sent each one."}.get(
            plan.direction, "The From and To columns show who each one was with.")
        text += f". {listed} To see one person's emails, type their full name or address."
        if n == 0:
            return "I found no " + text[len("0 "):]
        if info.get("cut"):
            text += f" The newest {MAX_MAILS:,} are listed."
        return text
    if who:
        link = {"sent": f"{verb} to {who}", "received": f"{verb} from {who}"}.get(plan.direction, f"with {who}")
    else:
        link = verb
    if info.get("own_to"):
        # "emails to jobs@acmetalent.test": an address at our own domain that we never sent to
        link = f"sent to {who}"
    text = f"{n:,} {noun}" + (f" {link}" if link else "")
    text += when
    text = _with_search(text, plan, when) + "."
    if info.get("own_to"):
        text += (" It is an address at this mailbox's own domain that we never sent to, so these are the ones we "
                 "received addressed to it.")
    if info.get("owner_named"):
        # "did dana send the invoice", Dana owning this mailbox: said plainly, never "none received from Dana"
        text += f" {info['owner_named']} owns this mailbox, so the emails from them are the ones we sent."
    text += _also_called(info, plan)
    if n == 0:
        return "I found no " + text[len("0 "):]          # "I found no emails we sent to …"
    if info.get("cut"):
        text += f" The newest {MAX_MAILS:,} are listed."
    return text
