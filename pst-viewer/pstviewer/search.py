"""Search box parsing, filters, sorting and filter counts over mail.db."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field

from . import indexdb, skills

TYPE_GROUPS = {
    "mail": ("mail", "report", "post"),
    "calendar": ("appointment", "meeting"),
    "contacts": ("contact", "distlist"),
    "tasks": ("task",),
    "notes": ("note", "journal"),
    "other": ("other",),
}

FIELD_COLUMNS = {
    "from": "sender_text", "sender": "sender_text",
    "to": "recipients_text", "cc": "recipients_text", "bcc": "recipients_text",
    "subject": "subject", "body": "body_text",
    "file": "att_names", "attachment": "att_names", "filename": "att_names",
    "location": "extra_text", "company": "extra_text", "phone": "extra_text",
}

SORTS = {
    "newest": "i.date DESC, i.id DESC",
    "oldest": "i.date ASC, i.id ASC",
    "sender": "lower(i.sender_name) ASC, i.date DESC",
    "subject": "lower(i.subject) ASC, i.date DESC",
    "largest": "i.size DESC, i.date DESC",
    "attachments": "i.att_count DESC, i.date DESC",
    "conversation": "i.thread_size DESC, i.thread_key, i.date DESC",
}

_TOKEN = re.compile(r'(-?)(?:([a-zA-Z]+):)?(?:"([^"]*)"|(\S+))')
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


@dataclass
class Query:
    where: list[str] = field(default_factory=list)
    params: list = field(default_factory=list)
    match: str | None = None
    exclude_match: str | None = None


def _fts_term(text: str, phrase: bool) -> str | None:
    text = text.strip()
    # A term with no letters or digits ("-", "&", "/", "@") has nothing the index can match and
    # would make the whole search return nothing, so it is left out.
    if not any(ch.isalnum() for ch in text):
        return None
    quoted = '"' + text.replace('"', '""') + '"'
    if not phrase and len(text) >= 2 and re.search(r"\w$", text):
        quoted += "*"
    return quoted


PREPARING = "Skill and attachment search are still being prepared for this mailbox."
_ATTACHMENT_WORDS = ("attachments", "attachment")
# Items with an attachment whose text (or file name) matches an FTS expression in the question index.
_ATT_MATCH = ("SELECT a.item_id FROM attachments a WHERE a.blob IN (SELECT t.blob FROM ix.att_text t "
              "WHERE t.rowid IN (SELECT rowid FROM ix.fts_att WHERE fts_att MATCH ?))")
_ATT_ANY = ("SELECT a.item_id FROM attachments a WHERE a.blob IN (SELECT t.blob FROM ix.att_text t "
            "WHERE t.status IN ('ok','truncated'))")


def _skill_cond(family: str, neg: bool, attachments_only: bool, query: Query) -> None:
    source = " AND source = 'attachment'" if attachments_only else ""
    cond = f"i.id IN (SELECT item_id FROM ix.item_skills WHERE family = ?{source})"
    query.where.append(f"NOT ({cond})" if neg else cond)
    query.params.append(family)


# A recipient's name and address as the index splits them into words ("Ravi Kumar ravi kumar bluepeak com"), so
# cc:ravi, cc:"ravi kumar", cc:bluepeak.com and cc:ravi.kumar@bluepeak.com read as they do in the index.
_SPLIT = ("@", ".", "-", "_", "+", "'", ",", "<", ">", "(", ")", '"')
_RECIPIENT_WORDS = "lower(rc.name || ' ' || rc.email)"
for _ch in _SPLIT:
    _RECIPIENT_WORDS = f"replace({_RECIPIENT_WORDS}, '{_ch.replace(chr(39), chr(39) * 2)}', ' ')"


def _recipient_cond(kind: str, value: str, phrase: bool, neg: bool, query: Query) -> bool:
    """cc:x and bcc:x: the emails with x among the recipients of that kind only (the index has one column for
    every recipient, which to:x reads). False when the value holds no word."""
    words = " ".join(re.findall(r"[^\W_]+", value.lower()))
    if not words:
        return False
    cond = (f"i.id IN (SELECT rc.item_id FROM recipients rc WHERE rc.kind = ? AND "
            f"' ' || {_RECIPIENT_WORDS} || ' ' LIKE ?)")
    query.where.append(f"NOT ({cond})" if neg else cond)
    # a word also matches longer words it starts, as in the index; a quoted phrase is whole words
    query.params += [kind, f"% {words} %" if phrase else f"% {words}%"]
    return True


def _sent_by_us() -> str:
    """Sent by us as mails._sent_sql reads it (the owner's emails, or those in a Sent folder), with no connection."""
    from .mails import SENT_FOLDER_NAMES        # here: mails imports this module
    names = ", ".join("'" + n.replace("'", "''") + "'" for n in SENT_FOLDER_NAMES)
    return f"(i.direction = 'sent' OR i.folder_id IN (SELECT id FROM folders WHERE lower(name) IN ({names})))"


def unanswered(received: bool, sent: str = "") -> str:
    """is:unanswered (received): an email sent to us with no email from us after it in its conversation (the
    index's conversations); is:awaiting: one of ours with no email to us after it. sent: "sent by us" on alias i
    (mails._sent_sql), else read from the folder names."""
    sent = sent or _sent_by_us()
    ours = sent.replace("i.", "j.")
    later = ("EXISTS (SELECT 1 FROM ix.item_flags g JOIN items j ON j.id = g.item_id "
             "WHERE g.conv = (SELECT h.conv FROM ix.item_flags h WHERE h.item_id = i.id) "
             f"AND j.parent_item_id IS NULL AND j.date > i.date AND {ours if received else 'NOT ' + ours})")
    # emails only (the index's conversations hold no calendar item or contact)
    return f"{'NOT ' + sent if received else sent} AND i.id IN (SELECT item_id FROM ix.item_flags) AND NOT {later}"


# has:resume and has:tracker: emails with an attachment the index read as a resume or a tracker
_ATT_ROLE = ("i.id IN (SELECT a.item_id FROM attachments a JOIN ix.att_text t ON t.blob = a.blob "
             "WHERE a.inline = 0 AND t.{col} = 1)")


def parse_search(q: str, query: Query, *, has_index: bool = False) -> None:
    """Turn the search box text into an FTS5 MATCH expression plus SQL filters.

    With the question index attached (has_index): skill:<name> finds emails tagged with that skill;
    in:attachments searches the plain words in attachment text; a plain C#, C++, .NET or Node.js is searched
    as that skill (the plain index cannot see the symbols); and "java" no longer matches "javascript"."""
    tokens = []
    for m in _TOKEN.finditer(q or ""):
        neg, fld, phrase, word = m.group(1), (m.group(2) or "").lower(), m.group(3), m.group(4)
        tokens.append((neg, fld, phrase, phrase if phrase is not None else (word or "")))
    is_or = [not fld and phrase is None and value == "OR" for _neg, fld, phrase, value in tokens]
    att_mode = any(not neg and fld == "in" and value.lower() in _ATTACHMENT_WORDS
                   for neg, fld, _phrase, value in tokens)
    if att_mode and not has_index:
        raise SearchError(PREPARING)

    positives: list[str] = []
    negatives: list[str] = []
    att_positives: list[str] = []
    att_negatives: list[str] = []
    pending_or = False
    last_list: list[str] | None = None
    for k, (neg, fld, phrase, value) in enumerate(tokens):
        if is_or[k]:
            pending_or = last_list is not None    # an OR right after a positive term
            continue
        # A skill is a SQL filter and cannot sit inside an FTS "a OR b", so OR'd words stay plain words.
        in_or_group = (k > 0 and is_or[k - 1]) or (k + 1 < len(tokens) and is_or[k + 1])
        if fld in ("has",) and value.lower().startswith("attach"):
            query.where.append("i.att_count > 0" if not neg else "i.att_count = 0")
            continue
        if fld == "has" and value.lower().rstrip("s") in ("resume", "tracker"):
            if not has_index:
                raise SearchError(PREPARING)
            cond = _ATT_ROLE.format(col="is_" + value.lower().rstrip("s"))
            query.where.append(f"NOT ({cond})" if neg else cond)
            continue
        if fld in ("cc", "bcc") and not in_or_group and _recipient_cond(fld, value, phrase is not None, bool(neg),
                                                                        query):
            continue
        if fld == "is":
            v = value.lower()
            cond = {"unread": "i.is_read = 0", "read": "i.is_read = 1", "flagged": "i.is_flagged = 1",
                    "important": "i.importance = 2", "encrypted": "i.crypto <> ''"}.get(v)
            if v in ("unanswered", "awaiting"):
                if not has_index:
                    raise SearchError(PREPARING)
                cond = unanswered(v == "unanswered")
            if cond:
                query.where.append(f"NOT ({cond})" if neg else cond)
                continue
        if fld in ("before", "after") and _DATE.match(value):
            if fld == "before":
                query.where.append("i.date < ?")
                query.params.append(value)
            else:
                query.where.append("i.date >= ?")
                query.params.append(value)
            continue
        if fld == "year" and value.isdigit():
            query.where.append("substr(i.date,1,4) = ?")
            query.params.append(value)
            continue
        if fld in ("type", "kind") and value.lower() in TYPE_GROUPS:
            types = TYPE_GROUPS[value.lower()]
            query.where.append(f"i.item_type IN ({','.join('?' * len(types))})")
            query.params.extend(types)
            continue
        if fld == "skill":
            if not has_index:
                raise SearchError(PREPARING)
            skill = skills.resolve(value)
            if skill is None:
                shown = " ".join(value.split())[:40]
                raise SearchError(f'No skill called "{shown}" (try a plain word search).')
            _skill_cond(skill.family, bool(neg), False, query)
            continue
        if fld == "in" and not neg and value.lower() in _ATTACHMENT_WORDS:
            continue    # attachment mode, handled below
        if fld in ("folder", "in"):
            # -in:sent leaves that folder's emails out (a folder there is not: nothing left out)
            query.where.append("(i.folder_id IS NULL OR i.folder_id NOT IN (SELECT id FROM folders WHERE lower(name) "
                               "LIKE ?))" if neg else "i.folder_id IN (SELECT id FROM folders WHERE lower(name) LIKE ?)")
            query.params.append(f"%{value.lower()}%")
            continue
        if fld in ("category", "tag", "topic"):
            col = {"category": "categories", "tag": "tags", "topic": "topics"}[fld]
            query.where.append(f"EXISTS (SELECT 1 FROM json_each(i.{col}) WHERE lower(value) LIKE ?)")
            query.params.append(f"%{value.lower()}%")
            continue
        if not fld and has_index and not in_or_group:
            skill = skills.resolve(value)
            if skill is not None and skills.has_symbol(skill.family):
                _skill_cond(skill.family, bool(neg), att_mode, query)
                continue
        no_star = has_index and phrase is None and skills.prefix_clash(value)
        term = _fts_term(value, phrase is not None or no_star)
        if term is None:
            continue
        col = FIELD_COLUMNS.get(fld)
        expr = f"{col} : {term}" if col else term
        # In attachment mode the plain words search attachment text; field terms (from:, subject:) still
        # search the email. An OR only joins two terms that search the same place.
        target_pos, target_neg = (att_positives, att_negatives) if att_mode and not fld else (positives, negatives)
        if neg:
            target_neg.append(expr)
        elif pending_or and last_list is target_pos:
            target_pos[-1] = f"({target_pos[-1]} OR {expr})"
            pending_or = False
        else:
            target_pos.append(expr)
            pending_or = False
            last_list = target_pos
    if positives:
        query.match = " AND ".join(positives)
    if negatives:
        query.exclude_match = " OR ".join(negatives)
    if att_positives:
        query.where.append(f"i.id IN ({_ATT_MATCH})")
        query.params.append(" AND ".join(att_positives))
    elif att_mode:
        query.where.append(f"i.id IN ({_ATT_ANY})")
    if att_negatives:
        query.where.append(f"i.id NOT IN ({_ATT_MATCH})")
        query.params.append(" OR ".join(att_negatives))


def build(params: dict, *, has_index: bool = False) -> Query:
    """Build WHERE clauses from request parameters (all optional). has_index: the question index is
    attached to the connection as "ix" (indexdb.attach)."""
    query = Query()
    query.where.append("i.parent_item_id IS NULL" if not params.get("q") else "1=1")

    if params.get("folder"):
        query.where.append("i.folder_id = ?")
        try:
            folder = int(params["folder"])
        except (TypeError, ValueError):
            raise SearchError("Unknown folder.") from None
        if not -2 ** 63 <= folder < 2 ** 63:         # past SQLite's INTEGER range: no such folder
            raise SearchError("Unknown folder.")
        query.params.append(folder)
    if params.get("type") in TYPE_GROUPS:
        types = TYPE_GROUPS[params["type"]]
        query.where.append(f"i.item_type IN ({','.join('?' * len(types))})")
        query.params.extend(types)
    if params.get("sender"):
        query.where.append("(i.sender_email = ? OR (i.sender_email = '' AND i.sender_name = ?))")
        query.params.extend([params["sender"], params["sender"]])
    if params.get("domain"):
        query.where.append("i.sender_domain = ?")
        query.params.append(params["domain"])
    if params.get("year"):
        query.where.append("substr(i.date,1,4) = ?")
        query.params.append(str(params["year"]))
    if params.get("month"):
        query.where.append("substr(i.date,1,7) = ?")
        query.params.append(str(params["month"]))
    if params.get("after"):
        query.where.append("i.date >= ?")
        query.params.append(params["after"])
    if params.get("before"):
        query.where.append("i.date < ?")
        query.params.append(params["before"])
    if params.get("has_att") in ("1", 1, True, "true"):
        query.where.append("i.att_count > 0")
    if params.get("att_kind"):
        query.where.append("EXISTS (SELECT 1 FROM attachments a WHERE a.item_id = i.id AND a.inline = 0 AND a.kind = ?)")
        query.params.append(params["att_kind"])
    for flag, cond in (("unread", "i.is_read = 0"), ("flagged", "i.is_flagged = 1"),
                       ("important", "i.importance = 2"), ("recovered", "i.provenance = 'orphan'")):
        if params.get(flag) in ("1", 1, True, "true"):
            query.where.append(cond)
    if params.get("direction") in ("sent", "internal", "external"):
        query.where.append("i.direction = ?")
        query.params.append(params["direction"])
    for name, col in (("tag", "tags"), ("topic", "topics"), ("category", "categories")):
        if params.get(name):
            query.where.append(f"EXISTS (SELECT 1 FROM json_each(i.{col}) WHERE value = ?)")
            query.params.append(params[name])
    if params.get("hide_dups") in ("1", 1, True, "true"):
        query.where.append("i.dup_of IS NULL")
    if params.get("thread"):
        query.where.append("i.thread_key = ?")
        query.params.append(params["thread"])

    if params.get("q"):
        parse_search(str(params["q"])[:500], query, has_index=has_index)
    return query


def _where(query: Query, include_match: bool = True) -> tuple[str, list]:
    clauses = list(query.where)
    params = list(query.params)
    if query.match and include_match:
        clauses.append("i.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
        params.append(query.match)
    if query.exclude_match:
        clauses.append("i.id NOT IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
        params.append(query.exclude_match)
    return " AND ".join(clauses) or "1=1", params


def ask_clause(q: str, *, has_index: bool) -> tuple[str, list]:
    """SQL "i.id IN (...)" for the emails the search box finds for `q`, run exactly as the search box runs it
    (an Ask's search, written by the AI from the question). Raises SearchError for a query it cannot read."""
    query = Query()
    parse_search(str(q or "")[:500], query, has_index=has_index)
    where, args = _where(query)
    return f"i.id IN (SELECT i.id FROM items i WHERE i.parent_item_id IS NULL AND {where})", args


def ask_check(q: str, *, has_index: bool = True) -> str:
    """The query as the search box reads it, or "" when it reads nothing (no word, no filter) or cannot be read."""
    text = " ".join(str(q or "").split())[:500]
    if not text:
        return ""
    query = Query()
    try:
        parse_search(text, query, has_index=has_index)
    except SearchError:
        return ""
    return text if (query.match or query.exclude_match or query.where) else ""


LIST_COLUMNS = """i.id, i.folder_id, i.item_type, i.subject, i.sender_name, i.sender_email, i.to_text, i.cc_text, i.date,
    i.preview, i.att_count, i.is_read, i.is_flagged, i.importance, i.crypto, i.tags, i.size, i.thread_size,
    i.start_at, i.end_at, i.location, i.all_day, i.dup_of, i.provenance, i.details, i.parent_item_id"""


class SearchError(ValueError):
    pass


def list_items(db: sqlite3.Connection, params: dict, offset: int = 0, limit: int = 100) -> dict:
    query = build(params, has_index=indexdb.has_index(db))
    where, args = _where(query)
    sort = params.get("sort") or ("relevance" if query.match else "newest")
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    jwhere, jargs = _where(query, include_match=False)
    try:
        total = db.execute(f"SELECT COUNT(*) FROM items i WHERE {where}", args).fetchone()[0]
        if sort == "relevance" and query.match:
            sql = f"""SELECT {LIST_COLUMNS},
                        snippet(fts, 3, char(2), char(3), ' … ', 14) AS snip
                      FROM fts JOIN items i ON i.id = fts.rowid
                      WHERE fts MATCH ? AND {jwhere}
                      ORDER BY bm25(fts, 6.0, 4.0, 2.0, 1.0, 3.0, 2.0), i.date DESC LIMIT ? OFFSET ?"""
            rows = db.execute(sql, [query.match, *jargs, limit, offset]).fetchall()
        else:
            order = SORTS.get(sort, SORTS["newest"])
            if query.match:
                sql = f"""SELECT {LIST_COLUMNS}, snippet(fts, 3, char(2), char(3), ' … ', 14) AS snip
                          FROM fts JOIN items i ON i.id = fts.rowid
                          WHERE fts MATCH ? AND {jwhere} ORDER BY {order} LIMIT ? OFFSET ?"""
                rows = db.execute(sql, [query.match, *jargs, limit, offset]).fetchall()
            else:
                sql = f"SELECT {LIST_COLUMNS}, NULL AS snip FROM items i WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?"
                rows = db.execute(sql, [*args, limit, offset]).fetchall()
    except sqlite3.OperationalError as exc:
        if "fts5" in str(exc).lower() or "syntax" in str(exc).lower() or "match" in str(exc).lower():
            raise SearchError("That search could not be understood. Try simpler words.") from exc
        raise
    items = []
    for r in rows:
        d = dict(r)
        d["tags"] = json.loads(d["tags"] or "[]")
        details = json.loads(d.pop("details") or "{}")
        if d["item_type"] == "contact":
            d["contact"] = {k: details.get(k) for k in ("company", "job_title", "emails") if details.get(k)}
        if d["item_type"] == "task":
            d["task"] = {k: details.get(k) for k in ("start", "due", "status", "percent") if details.get(k) is not None}
        items.append(d)
    return {"total": total, "offset": offset, "items": items, "sort": sort}


def facets(db: sqlite3.Connection, params: dict) -> dict:
    query = build(params, has_index=indexdb.has_index(db))
    where, args = _where(query)

    def rows(sql, extra=()):
        try:
            return db.execute(sql, [*args, *extra]).fetchall()
        except sqlite3.OperationalError:
            return []

    base = f"FROM items i WHERE {where}"
    out: dict = {}
    out["types"] = {r[0]: r[1] for r in rows(f"SELECT i.item_type, COUNT(*) {base} GROUP BY 1")}
    out["years"] = [[r[0], r[1]] for r in rows(
        f"SELECT substr(i.date,1,4) y, COUNT(*) {base} AND i.date IS NOT NULL GROUP BY 1 ORDER BY 1 DESC")]
    out["senders"] = [{"email": r[0], "name": r[1], "count": r[2]} for r in rows(
        f"""SELECT CASE WHEN i.sender_email <> '' THEN i.sender_email ELSE i.sender_name END k,
                   MAX(i.sender_name), COUNT(*) n {base} AND (i.sender_email <> '' OR i.sender_name <> '')
                   AND i.item_type IN ('mail','meeting','post','report')
            GROUP BY 1 ORDER BY n DESC LIMIT 15""")]
    out["domains"] = [[r[0], r[1]] for r in rows(
        f"SELECT i.sender_domain, COUNT(*) n {base} AND i.sender_domain <> '' GROUP BY 1 ORDER BY n DESC LIMIT 12")]
    for name, col in (("tags", "tags"), ("topics", "topics"), ("categories", "categories")):
        out[name] = [[r[0], r[1]] for r in rows(
            f"SELECT j.value, COUNT(*) n FROM items i, json_each(i.{col}) j WHERE {where} GROUP BY 1 ORDER BY n DESC LIMIT 20")]
    out["att_kinds"] = [[r[0], r[1]] for r in rows(
        f"""SELECT a.kind, COUNT(DISTINCT a.item_id) n FROM attachments a JOIN items i ON i.id = a.item_id
            WHERE a.inline = 0 AND {where} GROUP BY 1 ORDER BY n DESC""")]
    out["direction"] = {r[0]: r[1] for r in rows(f"SELECT i.direction, COUNT(*) {base} AND i.direction <> '' GROUP BY 1")}
    flags = rows(f"""SELECT SUM(i.att_count > 0), SUM(i.is_read = 0 AND i.item_type IN ('mail','meeting','post','report')),
                            SUM(i.is_flagged), SUM(i.importance = 2), SUM(i.dup_of IS NOT NULL),
                            SUM(i.provenance = 'orphan'), COUNT(*) {base}""")
    if flags:
        f = flags[0]
        out["flags"] = {"has_att": f[0] or 0, "unread": f[1] or 0, "flagged": f[2] or 0, "important": f[3] or 0,
                        "duplicates": f[4] or 0, "recovered": f[5] or 0}
        out["total"] = f[6] or 0
    return out


def overview(db: sqlite3.Connection) -> dict:
    """Numbers for the mailbox overview page."""
    def q(sql, *a):
        return db.execute(sql, a).fetchall()
    top = "parent_item_id IS NULL"
    return {
        "by_month": [[r[0], r[1]] for r in q(
            f"SELECT substr(date,1,7) m, COUNT(*) FROM items WHERE {top} AND date IS NOT NULL "
            "AND item_type IN ('mail','meeting','post','report') GROUP BY 1 ORDER BY 1")],
        "top_senders": [{"email": r[0], "name": r[1], "count": r[2]} for r in q(
            f"""SELECT sender_email, MAX(sender_name), COUNT(*) n FROM items WHERE {top} AND sender_email <> ''
                AND item_type IN ('mail','meeting','post','report') GROUP BY 1 ORDER BY n DESC LIMIT 10""")],
        "top_domains": [[r[0], r[1]] for r in q(
            f"SELECT sender_domain, COUNT(*) n FROM items WHERE {top} AND sender_domain <> '' "
            "AND item_type IN ('mail','meeting','post','report') GROUP BY 1 ORDER BY n DESC LIMIT 10")],
        "topics": [[r[0], r[1]] for r in q(
            f"SELECT j.value, COUNT(*) n FROM items, json_each(items.topics) j WHERE {top} GROUP BY 1 ORDER BY n DESC")],
        "tags": [[r[0], r[1]] for r in q(
            f"SELECT j.value, COUNT(*) n FROM items, json_each(items.tags) j WHERE {top} GROUP BY 1 ORDER BY n DESC")],
        "att_kinds": [[r[0], r[1], r[2]] for r in q(
            "SELECT kind, COUNT(*), COALESCE(SUM(size),0) FROM attachments WHERE inline = 0 GROUP BY 1 ORDER BY 2 DESC")],
        "types": {r[0]: r[1] for r in q(f"SELECT item_type, COUNT(*) FROM items WHERE {top} GROUP BY 1")},
        "direction": {r[0]: r[1] for r in q(f"SELECT direction, COUNT(*) FROM items WHERE {top} AND direction <> '' GROUP BY 1")},
        "date_range": list(q(f"SELECT MIN(date), MAX(date) FROM items WHERE {top} AND date IS NOT NULL "
                             "AND item_type IN ('mail','meeting','post','report')")[0]),
        "largest_attachments": [dict(r) for r in q(
            """SELECT a.id, a.filename, a.size, a.item_id, i.subject FROM attachments a JOIN items i ON i.id = a.item_id
               WHERE a.inline = 0 ORDER BY a.size DESC LIMIT 8""")],
    }
