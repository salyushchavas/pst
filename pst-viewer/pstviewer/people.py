"""Everyone in a mailbox, and one person's story, built with no AI.

directory_rows() lists people from the index (email headers and resumes): one row per person, merged only when
two addresses are the same person by a simple, exact rule (same full name at the same domain), plus candidates
who never emailed, plus the mailbox's own address book (Outlook contact cards and contact groups), whose phones and
addresses also fill in the rows of the people they describe. A name written only inside an email's text is no
correspondent and is not listed. person_timeline() lists one person's emails. template_summary() writes a few
fixed sentences from verified rows and the timeline; every sentence carries its sources.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from . import classify, cues, skills
from .askstore import ItemMeta, Row
from .textutil import email_day, emails_in, name_key, norm_phone

DIRECTORY_COLUMNS = ["company", "person", "emails", "phone", "skills", "hires_for", "emails_exchanged",
                     "first_seen", "last_seen"]
DIRECTORY_SYNONYMS = {"vendor": "company", "company": "company", "client": "company", "name": "person",
                      "person": "person", "email": "emails", "phone": "phone", "technology": "skills",
                      "skills": "skills", "skill": "skills", "hires": "hires_for", "requirements": "hires_for",
                      "emails exchanged": "emails_exchanged", "first seen": "first_seen", "last seen": "last_seen"}
DIRECTORY_LABELS = {"company": "Company", "person": "Person", "emails": "Email(s)", "phone": "Phone",
                    "skills": "Skills (from resume)", "hires_for": "Hires for", "emails_exchanged": "Emails exchanged",
                    "first_seen": "First seen", "last_seen": "Last seen"}
PERSONAL = "(personal email)"
CANDIDATE = "(candidate)"
# "Emails exchanged" of a person known only from the address book: none, and where they are written down
IN_CONTACTS = "0 (in Outlook Contacts)"
IN_GROUP = "0 (in an Outlook contact group)"
_CHUNK = 500


def _plural(phrase: str) -> str:
    """A regex for a word and its plural ("company" -> companies, "email" -> emails)."""
    if phrase.endswith("y"):
        return re.escape(phrase[:-1]) + r"(?:y|ies)"
    return re.escape(phrase) + r"(?:s|es)?"


def directory_columns(request: str) -> list[dict]:
    """The directory's columns. Columns the request names are shown, with Person, and the rest hidden
    (show_column brings them back); a request that names none shows them all."""
    low = (request or "").casefold()
    wanted: set[str] = set()
    for phrase in sorted(DIRECTORY_SYNONYMS, key=len, reverse=True):
        pattern = r"(?<![a-z])" + _plural(phrase) + r"(?![a-z])"
        if re.search(pattern, low):
            wanted.add(DIRECTORY_SYNONYMS[phrase])
            low = re.sub(pattern, " ", low)
    if wanted:
        wanted.add("person")  # every row needs to say who it is, even when only emails or phones were asked for
    # A list of companies ("all vendors", "every client") starts with the company; a list of people with the person.
    order = DIRECTORY_COLUMNS if _COMPANY_LIST.search(request or "") else \
        ["person"] + [k for k in DIRECTORY_COLUMNS if k != "person"]
    return [{"key": k, "label": DIRECTORY_LABELS[k], "field": k, "hidden": bool(wanted) and k not in wanted}
            for k in order]


_COMPANY_LIST = re.compile(r"(?i)\b(?:vendors?|compan(?:y|ies)|clients?|firms?|partners?|employers?|domains?)\b")


# ---------------------------------------------------------------------------------------------------------------

def _json_list(raw) -> list:
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return list(v) if isinstance(v, list) else []


def _label(family: str) -> str:
    for s in skills.TAXONOMY:
        if s.family == family:
            return s.label
    return family


def _chunks(ids: list[int]):
    for i in range(0, len(ids), _CHUNK):
        yield ids[i:i + _CHUNK]


def _cell(v, norm, src: list[dict]) -> dict:
    if v in (None, ""):
        return {"v": "Not stated", "norm": None, "src": [], "also": [], "flag": "missing"}
    return {"v": str(v), "norm": norm, "src": src, "also": [], "flag": "ok"}


def item_metas(conn, ids: list[int]) -> list[ItemMeta]:
    """Date, sender, the first 6 recipients, subject, folder and attachment names of the given items."""
    ids = sorted({i for i in ids if i is not None})
    out: list[ItemMeta] = []
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        recips: dict[int, list[str]] = {}
        for item_id, name, email in conn.execute(
                f"SELECT item_id, name, email FROM recipients WHERE item_id IN ({marks}) ORDER BY rowid", chunk):
            recips.setdefault(item_id, []).append(_addr(name, email))
        for item_id, date_, sname, semail, subject, folder, att in conn.execute(
                f"SELECT i.id, i.date, i.sender_name, i.sender_email, i.subject, f.path, i.att_names "
                f"FROM items i LEFT JOIN folders f ON f.id = i.folder_id WHERE i.id IN ({marks})", chunk):
            rs = recips.get(item_id, [])
            shown = ", ".join(rs[:6]) + (f" +{len(rs) - 6} more" if len(rs) > 6 else "")
            out.append(ItemMeta(item_id=item_id, date=date_ or "", sender=_addr(sname, semail), recipients=shown,
                                subject=(subject or "")[:200], folder=folder or "", att_names=att or ""))
    return out


def _addr(name: str | None, email: str | None) -> str:
    name, email = (name or "").strip(), (email or "").strip()
    if name and email and name.lower() != email.lower():
        return f"{name} <{email}>"
    return email or name


def _first_last(conn, sql_min: str, sql_max: str, ids: list[int]) -> dict[int, tuple]:
    """key -> (first item, first date, last item, last date), using SQLite's bare-column MIN/MAX rule."""
    out: dict[int, list] = {}
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        for key, item, d in conn.execute(sql_min.format(marks=marks), chunk):
            out.setdefault(key, [None, None, None, None])[0:2] = [item, d]
        for key, item, d in conn.execute(sql_max.format(marks=marks), chunk):
            out.setdefault(key, [None, None, None, None])[2:4] = [item, d]
    return {k: tuple(v) for k, v in out.items()}


def _src(first, last) -> list[dict]:
    out = []
    for i in (first, last):
        if i is not None and {"item_id": i} not in out:
            out.append({"item_id": i})
    return out


def directory_rows(conn, *, limit: int = 20_000) -> tuple[list[Row], list[ItemMeta]]:
    """One row per person in the mailbox (no AI). `conn` is a mail.db connection with ix attached."""
    people = conn.execute("SELECT pid, email, name, names, name_key, domain, kind, phones, n_from, n_to, first_at, "
                          "last_at FROM ix.people WHERE kind NOT IN ('role', 'owner')").fetchall()
    # Merge: the same full name (2+ tokens) at the same domain. Freemail addresses are never merged by name.
    groups: dict[tuple, list] = {}
    for p in people:
        key = p[4] or ""
        if key.count(" ") >= 1 and p[6] != "freemail":
            groups.setdefault(("n", key, p[5] or ""), []).append(p)
        else:
            groups.setdefault(("p", p[0]), []).append(p)
    pids = [p[0] for p in people]
    resume_skills: dict[int, set[str]] = {}
    by_email: dict[str, int] = {}
    for p in people:
        if p[1]:
            by_email[p[1].lower()] = p[0]
    cands = conn.execute("SELECT cid, name, name_key, emails, phones, skills, pid, ambiguous FROM ix.candidates"
                         ).fetchall()
    loose_cands = []
    for cid, name, key, emails, phones, fams, pid, _ambiguous in cands:
        emails_l = [e.lower() for e in _json_list(emails) if isinstance(e, str)]
        owner_pid = pid if pid is not None else next((by_email[e] for e in emails_l if e in by_email), None)
        if owner_pid is not None:
            resume_skills.setdefault(owner_pid, set()).update(f for f in _json_list(fams) if isinstance(f, str))
        else:
            loose_cands.append((cid, name, key, emails_l, _json_list(phones), _json_list(fams)))
    hires: dict[int, Counter] = {}
    for chunk in _chunks(pids):
        marks = ",".join("?" * len(chunk))
        for pid, family, n in conn.execute(
                "SELECT pi.pid, s.family, COUNT(DISTINCT pi.item_id) FROM ix.person_items pi "
                "JOIN ix.item_flags f ON f.item_id = pi.item_id AND f.doc_type = 'requirement' "
                "JOIN ix.item_skills s ON s.item_id = pi.item_id "
                f"WHERE pi.role = 'from' AND pi.pid IN ({marks}) GROUP BY pi.pid, s.family", chunk):
            hires.setdefault(pid, Counter())[family] += n
    seen = _first_last(
        conn,
        "SELECT pi.pid, pi.item_id, MIN(i.date) FROM ix.person_items pi JOIN items i ON i.id = pi.item_id "
        "JOIN ix.item_flags f ON f.item_id = pi.item_id WHERE pi.pid IN ({marks}) GROUP BY pi.pid",
        "SELECT pi.pid, pi.item_id, MAX(i.date) FROM ix.person_items pi JOIN items i ON i.id = pi.item_id "
        "JOIN ix.item_flags f ON f.item_id = pi.item_id WHERE pi.pid IN ({marks}) GROUP BY pi.pid", pids)

    rows: list[tuple[tuple, str, dict]] = []
    for members in groups.values():
        rows.append(_person_row(members, resume_skills, hires, seen))
    cids = [c[0] for c in loose_cands]
    mentioned = {}
    for chunk in _chunks(cids):
        marks = ",".join("?" * len(chunk))
        for cid, n in conn.execute(f"SELECT cid, COUNT(DISTINCT item_id) FROM ix.candidate_mentions "
                                   f"WHERE cid IN ({marks}) GROUP BY cid", chunk):
            mentioned[cid] = n
    cseen = _first_last(
        conn,
        "SELECT cm.cid, cm.item_id, MIN(i.date) FROM ix.candidate_mentions cm JOIN items i ON i.id = cm.item_id "
        "WHERE cm.cid IN ({marks}) GROUP BY cm.cid",
        "SELECT cm.cid, cm.item_id, MAX(i.date) FROM ix.candidate_mentions cm JOIN items i ON i.id = cm.item_id "
        "WHERE cm.cid IN ({marks}) GROUP BY cm.cid", cids)
    for cid, name, _key, emails, phones, fams in loose_cands:
        rows.append(_candidate_row(cid, name, emails, phones, fams, mentioned.get(cid, 0), cseen.get(cid)))
    rows += _address_book(conn, rows)

    rows.sort(key=lambda r: r[0])
    rows = rows[:max(0, int(limit))]
    out: list[Row] = []
    items: list[int] = []
    for n, (_, row_key, cells) in enumerate(rows, 1):
        out.append(Row(row_id=n, row_key=row_key, anchored=True, info={"kind": "directory", "cells": cells}))
        for c in cells.values():
            items.extend(s["item_id"] for s in c["src"] if "item_id" in s)
    return out, item_metas(conn, items)


def _person_row(members: list, resume_skills: dict, hires: dict, seen: dict) -> tuple[tuple, str, dict]:
    pids = sorted(m[0] for m in members)
    names = Counter()
    for m in members:
        for n in [m[2]] + [x for x in _json_list(m[3]) if isinstance(x, str)]:
            if n and n.strip() and "@" not in n:
                names[n.strip()] += 1
    domain = members[0][5] or ""
    company = PERSONAL if members[0][6] == "freemail" else domain
    emails = sorted({m[1].lower() for m in members if m[1]})
    # no display name in any email: the address says who it is (never a "Not stated" person)
    person = names.most_common(1)[0][0] if names else (emails[0] if emails else "")
    phones: list[str] = []
    for m in members:
        for ph in _json_list(m[7]):
            if isinstance(ph, str) and ph not in phones:
                phones.append(ph)
    fams = sorted({f for pid in pids for f in resume_skills.get(pid, set())}, key=_label)
    hire = Counter()
    for pid in pids:
        hire.update(hires.get(pid, Counter()))
    exchanged = sum((m[8] or 0) + (m[9] or 0) for m in members)
    firsts = [seen[p] for p in pids if p in seen]
    first = min((f for f in firsts if f[1]), key=lambda f: f[1], default=None)
    last = max((f for f in firsts if f[3]), key=lambda f: f[3], default=None)
    first_item, first_date = (first[0], first[1]) if first else (None, min((m[10] or "" for m in members), default=""))
    last_item, last_date = (last[2], last[3]) if last else (None, max((m[11] or "" for m in members), default=""))
    src = _src(first_item, last_item)
    cells = {
        "company": _cell(company, company.casefold(), src),
        "person": _cell(person, person.casefold(), src),
        "emails": _cell("; ".join(emails), "; ".join(emails), src),
        "phone": _cell("; ".join(phones[:3]), "; ".join(phones[:3]), src),
        "skills": _cell(", ".join(_label(f) for f in fams), ", ".join(fams), src),
        "hires_for": _cell(", ".join(_label(f) for f, _ in hire.most_common(5)), None, src),
        "emails_exchanged": _cell(str(exchanged), exchanged, src),
        "first_seen": _cell((first_date or "")[:10], (first_date or "")[:10] or None, src),
        "last_seen": _cell((last_date or "")[:10], (last_date or "")[:10] or None, src),
    }
    order = (company in (PERSONAL, CANDIDATE), company.casefold(), person.casefold(), emails[0] if emails else "")
    return order, f"dir:p{pids[0]}", cells


def _candidate_row(cid: int, name: str, emails: list[str], phones: list, fams: list, mentions: int,
                   seen: tuple | None) -> tuple[tuple, str, dict]:
    first_item, first_date, last_item, last_date = seen or (None, "", None, "")
    src = _src(first_item, last_item)
    fams = sorted({f for f in fams if isinstance(f, str)}, key=_label)
    phones = [p for p in phones if isinstance(p, str)]
    cells = {
        "company": _cell(CANDIDATE, CANDIDATE, src),
        "person": _cell(name or "", (name or "").casefold(), src),
        "emails": _cell("; ".join(emails), "; ".join(emails), src),
        "phone": _cell("; ".join(phones[:3]), "; ".join(phones[:3]), src),
        "skills": _cell(", ".join(_label(f) for f in fams), ", ".join(fams), src),
        "hires_for": _cell("", None, src),
        "emails_exchanged": _cell(f"0 (mentioned in {mentions} email{'s' if mentions != 1 else ''})", 0, src),
        "first_seen": _cell((first_date or "")[:10], (first_date or "")[:10] or None, src),
        "last_seen": _cell((last_date or "")[:10], (last_date or "")[:10] or None, src),
    }
    order = (True, CANDIDATE, (name or "").casefold(), emails[0] if emails else "")
    return order, f"dir:c{cid}", cells


# ---------------------------------------------------------------------------------------------------------------
# The address book: Outlook contact cards and the members of Outlook contact groups (top-level items, never a
# duplicate copy or one attached to an email)

def _book_entries(conn) -> list[dict]:
    """Each contact card, and each contact group member with an address: {item, name, emails, phones, company,
    how}. Addresses lowercased; phones as the index keeps them (norm_phone) where they read as one."""
    out: list[dict] = []
    for iid, subject, sname, semail, details in conn.execute(
            "SELECT id, subject, sender_name, sender_email, details FROM items WHERE item_type = 'contact' "
            "AND parent_item_id IS NULL AND dup_of IS NULL ORDER BY id"):
        try:
            d = json.loads(details or "{}")
        except ValueError:
            d = {}
        d = d if isinstance(d, dict) else {}
        emails: list[str] = []
        for raw in [*(d.get("emails") if isinstance(d.get("emails"), list) else []), semail]:
            for e in emails_in(str(raw or ""))[:1]:
                if e not in emails:
                    emails.append(e)
        phones = []
        raw_phones = d.get("phones") if isinstance(d.get("phones"), dict) else {}
        for label, ph in raw_phones.items():
            if isinstance(ph, str) and ph.strip() and "fax" not in str(label).lower() \
                    and "pager" not in str(label).lower():
                phones.append(norm_phone(ph) or " ".join(ph.split())[:40])
        name = ""
        for cand in (d.get("name"), " ".join(str(d.get(k) or "") for k in ("first_name", "last_name")), sname, subject):
            cand = " ".join(str(cand or "").split())
            if cand and "@" not in cand:
                name = cand[:120]
                break
        company = " ".join(str(d.get("company") or "").split())[:120]
        out.append({"item": iid, "name": name, "emails": emails, "phones": phones, "company": company,
                    "how": "contact"})
    for iid, name, email in conn.execute(
            "SELECT i.id, r.name, r.email FROM recipients r JOIN items i ON i.id = r.item_id "
            "WHERE i.item_type = 'distlist' AND i.parent_item_id IS NULL AND i.dup_of IS NULL AND r.kind = 'member' "
            "ORDER BY i.id, r.rowid"):
        emails = emails_in(str(email or ""))[:1]
        if not emails:
            continue          # a member with no address: nothing says who it is
        name = " ".join(str(name or "").split())
        out.append({"item": iid, "name": "" if "@" in name else name[:120], "emails": emails, "phones": [],
                    "company": "", "how": "group"})
    return out


def _split(v: str) -> list[str]:
    return [] if v in ("", "Not stated") else [x.strip() for x in v.split(";") if x.strip()]


def _domain(email: str) -> str:
    return email.rsplit("@", 1)[-1] if "@" in email else ""


def _add_phones(cells: dict, phones: list[str]) -> None:
    """A row's phones and the card's, each once (by its digits), at most 3 as the directory shows them."""
    have = _split(cells["phone"]["v"])
    seen = {norm_phone(p) or p for p in have}
    for ph in phones:
        k = norm_phone(ph) or ph
        if k not in seen and len(have) < 3:
            seen.add(k)
            have.append(ph)
    shown = "; ".join(have)
    if shown != (cells["phone"]["v"] if cells["phone"]["v"] != "Not stated" else ""):
        cells["phone"] = _cell(shown, shown, cells["phone"]["src"])


def _address_book(conn, rows: list[tuple[tuple, str, dict]]) -> list[tuple[tuple, str, dict]]:
    """The address book in the directory. A card or member whose address (or, at a company's domain, whose full
    name) is already a row's fills in that row: its phones, and its other addresses. The rest are rows of their
    own, one per person (cards that share an address are one), with no emails exchanged. The owner's own card and
    shared mailboxes (jobs@, info@ ...) are left out, as in the rest of the directory."""
    entries = _book_entries(conn)
    if not entries:
        return []
    from .preindex import ROLE_LOCALS            # here: preindex is heavy and imports much
    left_out: set[str] = set()
    try:
        left_out = {str(r[0]).lower() for r in conn.execute("SELECT email FROM ix.people WHERE kind IN ('owner', "
                                                            "'role')") if r[0]}
        from . import indexdb
        own = str(indexdb.owner(conn).get("email") or "").lower()
        if own:
            left_out.add(own)
    except Exception:                            # no index attached: nothing more to leave out
        pass
    at: dict[str, int] = {}                      # an address -> its row
    named: dict[tuple[str, str], int] = {}       # (full name, company domain) -> its row, as the directory merges
    for k, (_order, _key, cells) in enumerate(rows):
        for e in _split(cells["emails"]["v"]):
            at.setdefault(e.lower(), k)
            nk, dom = name_key(cells["person"]["v"]), _domain(e.lower())
            if nk.count(" ") >= 1 and dom and not classify.is_public_domain(dom):
                named.setdefault((nk, dom), k)
    book: list[dict] = []
    book_at: dict[str, int] = {}
    for e in entries:
        emails = [x for x in e["emails"] if x not in left_out and x.split("@", 1)[0] not in ROLE_LOCALS]
        if (e["emails"] and not emails) or (not emails and not e["phones"]):
            continue        # the owner's own card or a shared mailbox's; or a name with nothing to reach them by
        hits = sorted({at[x] for x in emails if x in at})
        nk = name_key(e["name"])
        if not hits and nk.count(" ") >= 1:
            hits = sorted({named[(nk, _domain(x))] for x in emails if (nk, _domain(x)) in named})
        if hits:
            for k in hits:
                _add_phones(rows[k][2], e["phones"])
            extra = [x for x in emails if x not in at]
            if extra:
                cells = rows[hits[0]][2]
                shown = "; ".join(sorted({*(x.lower() for x in _split(cells["emails"]["v"])), *extra}))
                cells["emails"] = _cell(shown, shown, cells["emails"]["src"])
                for x in extra:
                    at[x] = hits[0]
            continue
        j = next((book_at[x] for x in emails if x in book_at), None)
        if j is None:
            j = len(book)
            book.append({"items": [], "names": Counter(), "emails": [], "phones": [], "company": "", "how": set()})
        b = book[j]
        b["items"].append(e["item"])
        if e["name"]:
            b["names"][e["name"]] += 1
        for x in emails:
            if x not in b["emails"]:
                b["emails"].append(x)
            book_at[x] = j
        for ph in e["phones"]:
            if (norm_phone(ph) or ph) not in {norm_phone(p) or p for p in b["phones"]}:
                b["phones"].append(ph)
        b["company"] = b["company"] or e["company"]
        b["how"].add(e["how"])
    return [_book_row(b) for b in book]


def _book_row(b: dict) -> tuple[tuple, str, dict]:
    emails = sorted(b["emails"])
    first = emails[0] if emails else ""
    if first:
        company = PERSONAL if classify.is_public_domain(_domain(first)) else _domain(first)
    else:
        company = b["company"]
    person = b["names"].most_common(1)[0][0] if b["names"] else first
    src = [{"item_id": i} for i in sorted(set(b["items"]))[:2]]
    note = IN_CONTACTS if "contact" in b["how"] else IN_GROUP
    phones = b["phones"][:3]
    cells = {
        "company": _cell(company, company.casefold() or None, src),
        "person": _cell(person, person.casefold(), src),
        "emails": _cell("; ".join(emails), "; ".join(emails), src),
        "phone": _cell("; ".join(phones), "; ".join(phones), src),
        "skills": _cell("", None, src),
        "hires_for": _cell("", None, src),
        "emails_exchanged": _cell(note, 0, src),
        "first_seen": _cell("", None, src),
        "last_seen": _cell("", None, src),
    }
    order = (company in (PERSONAL, CANDIDATE), company.casefold(), person.casefold(), first)
    return order, f"dir:k{min(b['items'])}", cells


# ---------------------------------------------------------------------------------------------------------------

def _person_ids(conn, who: dict) -> tuple[list[int], list[int]]:
    """(pids, cids) for a resolved person: a pid brings its candidates, a cid brings its person."""
    pids: set[int] = set()
    cids: set[int] = set()
    if who.get("pid") is not None:
        pids.add(int(who["pid"]))
    if who.get("cid") is not None:
        cids.add(int(who["cid"]))
    email = str(who.get("email") or "").lower().strip()
    if email and not pids:
        for (pid,) in conn.execute("SELECT pid FROM ix.people WHERE email = ?", (email,)):
            pids.add(pid)
    # The same rule as the directory: the same full name at the same (non-freemail) domain is one person.
    for pid in list(pids):
        r = conn.execute("SELECT name_key, domain, kind FROM ix.people WHERE pid = ?", (pid,)).fetchone()
        if r and (r[0] or "").count(" ") >= 1 and r[2] not in ("freemail", "role", "owner"):
            for (other,) in conn.execute("SELECT pid FROM ix.people WHERE name_key = ? AND domain = ? "
                                         "AND kind NOT IN ('freemail', 'role', 'owner')", (r[0], r[1] or "")):
                pids.add(other)
    for pid in list(pids):
        for (cid,) in conn.execute("SELECT cid FROM ix.candidates WHERE pid = ?", (pid,)):
            cids.add(cid)
    for cid in list(cids):
        for (pid,) in conn.execute("SELECT pid FROM ix.candidates WHERE cid = ? AND pid IS NOT NULL", (cid,)):
            pids.add(pid)
    return sorted(pids), sorted(cids)


def own_mentions(conn, cids) -> tuple[set[int], set[str]]:
    """(items, conversations) the pre-index ties to these candidates. A candidate whose name another one shares
    (ambiguous) counts a mention by its name alone only in a conversation where its email, phone or resume ties
    it too: elsewhere the name may be the other person's (the pre-index links a name to every candidate who has
    it). The conversations are those of the ties that are not by name alone (every tie of a name no one else
    has)."""
    items: set[int] = set()
    convs: set[str] = set()
    for chunk in _chunks(sorted({int(c) for c in cids or []})):
        marks = ",".join("?" * len(chunk))
        shared = {c for (c,) in conn.execute(f"SELECT cid FROM ix.candidates WHERE ambiguous = 1 AND cid IN ({marks})",
                                             chunk)}
        rows = conn.execute(f"SELECT m.cid, m.item_id, m.how, f.conv FROM ix.candidate_mentions m "
                            f"LEFT JOIN ix.item_flags f ON f.item_id = m.item_id WHERE m.cid IN ({marks})",
                            chunk).fetchall()
        tied: dict[int, set[str]] = {}
        for cid, _item, how, conv in rows:
            if conv and (how != "name" or cid not in shared):
                tied.setdefault(cid, set()).add(conv)
        for cid, item, how, conv in rows:
            if how != "name" or cid not in shared or (conv and conv in tied.get(cid, ())):
                items.add(item)
        convs |= {c for cs in tied.values() for c in cs}
    return items, convs


def person_convs(conn, who: dict) -> list[str]:
    """The conversations tied to a resolved person by more than a shared name: their own emails, and the
    candidate mentions own_mentions keeps by email, phone or resume. The table tells a namesake's rows apart
    with them (table._choose)."""
    pids, cids = _person_ids(conn, who or {})
    _, convs = own_mentions(conn, cids)
    for chunk in _chunks(pids):
        marks = ",".join("?" * len(chunk))
        convs |= {c for (c,) in conn.execute(
            f"SELECT DISTINCT f.conv FROM ix.person_items p JOIN ix.item_flags f ON f.item_id = p.item_id "
            f"WHERE p.pid IN ({marks})", chunk) if c}
    return sorted(convs)


def person_timeline(conn, who: dict, *, limit: int = 200, tz_min: int = 0) -> tuple[list[dict], list[ItemMeta]]:
    """One person's emails, newest first (no AI): the emails they sent or received and the emails that mention
    them as a candidate (by name only where the name is theirs alone, see own_mentions). Mass mail is left out
    unless they sent it. Dates are days of the user's time zone (`tz_min`)."""
    pids, cids = _person_ids(conn, who or {})
    role: dict[int, str] = {}
    for chunk in _chunks(pids):
        marks = ",".join("?" * len(chunk))
        for item_id, r in conn.execute(f"SELECT item_id, role FROM ix.person_items WHERE pid IN ({marks})", chunk):
            if r == "from" or item_id not in role:
                role[item_id] = "from" if r == "from" else "to"
    for item_id in sorted(own_mentions(conn, cids)[0]):
        role.setdefault(item_id, "mention")
    ids = sorted(role)
    rows: list[tuple] = []
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        rows += conn.execute(
            "SELECT i.id, i.date, i.subject, i.sender_name, i.sender_email, f.doc_type, f.mass FROM items i "
            f"JOIN ix.item_flags f ON f.item_id = i.id WHERE i.id IN ({marks})", chunk).fetchall()
    rows = [r for r in rows if not r[6] or role.get(r[0]) == "from"]
    rows.sort(key=lambda r: (r[1] or "", r[0]), reverse=True)
    rows = rows[:max(0, int(limit))]
    keep = [r[0] for r in rows]
    fams: dict[int, list[str]] = {}
    firsts: dict[int, str] = {}
    for chunk in _chunks(keep):
        marks = ",".join("?" * len(chunk))
        for item_id, family in conn.execute(
                f"SELECT item_id, family FROM ix.item_skills WHERE item_id IN ({marks}) ORDER BY hits DESC", chunk):
            lst = fams.setdefault(item_id, [])
            if family not in lst:
                lst.append(family)
        for item_id, name, email in conn.execute(
                f"SELECT item_id, name, email FROM recipients WHERE item_id IN ({marks}) ORDER BY rowid", chunk):
            firsts.setdefault(item_id, _addr(name, email))
    timeline: list[dict] = []
    for n, (item_id, date_, subject, sname, semail, doc_type, _) in enumerate(rows, 1):
        direction = role.get(item_id, "mention")
        counterpart = firsts.get(item_id, "") if direction == "from" else _addr(sname, semail)
        timeline.append({"n": n, "date": email_day(date_, tz_min), "direction": direction,
                         "doc_type": doc_type or "other", "subject": (subject or "")[:80], "counterpart": counterpart,
                         "skills": [_label(f) for f in fams.get(item_id, [])[:3]], "item_id": item_id})
    return timeline, item_metas(conn, keep)


# ---------------------------------------------------------------------------------------------------------------

def _get(row: dict, field: str) -> dict | None:
    cell = (row.get("cells") or {}).get(field)
    if not isinstance(cell, dict) or cell.get("flag") in ("missing", "pending"):
        return None
    return cell


def _stated(cell: dict | None) -> dict | None:
    return cell if cell and cell.get("flag") != "from_email" else None


def _srcs(*cells) -> list[dict]:
    out: list[dict] = []
    for c in cells:
        for s in (c or {}).get("src", []) if c else []:
            if isinstance(s, dict) and s not in out and ("fact_id" in s or "item_id" in s):
                out.append(s)
    return out[:10]


def _month(iso: str | None) -> str:
    if not iso or len(iso) < 7:
        return ""
    try:
        y, m = int(iso[:4]), int(iso[5:7])
    except ValueError:
        return ""
    return f"{('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')[m - 1]} {y}"


def _day(iso: str | None) -> str:
    m = _month(iso)
    if not m or len(iso or "") < 10:
        return m
    return f"{m[:3]} {int(iso[8:10])}, {iso[:4]}"


def template_summary(rows: list[dict], timeline: list[dict], who: dict) -> list[dict]:
    """Fixed sentences about one person, each with its sources. `rows` are the person's Answer rows
    (table.materialize rows, cells keyed by field). A sentence whose facts are missing is left out."""
    out: list[dict] = []
    if timeline:
        dated = [t for t in timeline if t.get("date")]
        n = int((who or {}).get("n_items") or 0) or len(timeline)
        n = max(n, len(timeline))
        if dated:
            oldest = min(dated, key=lambda t: t["date"])
            newest = max(dated, key=lambda t: t["date"])
            out.append({"text": f"{n} email{'s' if n != 1 else ''} from {_day(oldest['date'])} to "
                                f"{_day(newest['date'])}.",
                        "src": _src(oldest.get("item_id"), newest.get("item_id"))})
    events = [(r, _get(r, "event")) for r in rows or []]

    def of(kind: set[str]) -> list[dict]:
        return [r for r, c in events if c and (c.get("norm") in kind)]

    subs = of({"submitted"})
    if subs:
        # A submission's date is its email's sent date when it states none (from_email): the months then cite
        # those emails as their source, like every other sentence.
        date_cells = [c for c in (_get(r, "event_date") for r in subs) if c]
        dates = sorted(d for d in (str(c.get("norm") or "") for c in date_cells) if d)
        vendors = list(dict.fromkeys(str(_get(r, "vendor")["v"]) for r in subs if _get(r, "vendor")))
        text = f"Submitted {len(subs)} time{'s' if len(subs) != 1 else ''}"
        if dates:
            first, last = _month(dates[0]), _month(dates[-1])
            text += f" ({first})" if first == last else f" ({first}-{last})"
        if vendors:
            text += " via " + ", ".join(vendors)
        out.append({"text": text + ".",
                    "src": _srcs(*[c for r in subs for c in (_get(r, "event"), _get(r, "vendor"))], *date_cells)})
    interviews = of({"interview"})
    if interviews:
        out.append({"text": f"Interviews: {len(interviews)}.", "src": _srcs(*[_get(r, "event") for r in interviews])})
    placements = []
    for r in of(set(cues.PLACED_EVENTS) | {"placed"}):
        client, vendor = _get(r, "end_client"), _get(r, "vendor")
        if not client and not vendor:
            continue
        # never the email's sent date (from_email) told as a start date
        start = _get(r, "start_date") or _stated(_get(r, "event_date"))
        rate = _get(r, "rate")
        placements.append((client, vendor, start, rate, _get(r, "event")))
    # One sentence per placement: an offer accepted, "placed" and "started" on the same day at the same client
    # are one placement, told with the most detail any of them has.
    told: set[tuple] = set()
    for client, vendor, start, rate, event in sorted(placements, key=lambda p: -sum(1 for c in p[:4] if c)):
        same = ((client or {}).get("v"), (start or {}).get("v"))
        if same in told:
            continue
        told.add(same)
        text = "Placed" + (f" at {client['v']}" if client else "") + (f" via {vendor['v']}" if vendor else "")
        if start:
            # The same "Mar 11, 2024" form as the first sentence, not the table's sortable ISO form.
            iso = str(start.get("norm") or "")
            text += f", start {_day(iso) if re.fullmatch(r'\d{4}-\d\d-\d\d', iso) else start['v']}"
        if rate:
            text += f", {rate['v']}"
        out.append({"text": text + ".", "src": _srcs(event, client, vendor, start, rate)})
    labels: list[str] = []
    tech_cells = []
    for r in rows or []:
        c = _get(r, "technology")
        if c:
            tech_cells.append(c)
            labels += [x.strip() for x in str(c["v"]).split(",") if x.strip()]
    for t in timeline or []:
        labels += list(t.get("skills") or [])
    labels = list(dict.fromkeys(labels))
    if labels:
        src = _srcs(*tech_cells) or [{"item_id": t["item_id"]} for t in (timeline or []) if t.get("skills")][:5]
        out.append({"text": "Skills seen: " + ", ".join(labels[:12]) + ".", "src": src})
    return out
