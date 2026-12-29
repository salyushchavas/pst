"""Search box parsing, filters, sorting and filter counts over mail.db."""

from __future__ import annotations

import functools
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from . import indexdb, skills, textutil

try:
    from zoneinfo import ZoneInfo
except ImportError:          # pragma: no cover - Python without zoneinfo: the offset alone is used
    ZoneInfo = None

# type:email reads as type:mail (the Help names emails; the groups' own key is "mail")
_TYPE_ALIASES = {"email": "mail", "emails": "mail", "mails": "mail", "message": "mail", "messages": "mail",
                 "event": "calendar", "events": "calendar", "contact": "contacts", "task": "tasks", "note": "notes"}


def _negate_since(query, n_where: int, neg) -> None:
    """A filter written with a minus (-year:2025, -type:calendar, -before:…) leaves its emails out: the conditions
    it added (from n_where on) become one NOT (…). Their parameters keep their order, so they still line up."""
    if neg and len(query.where) > n_where:
        added = query.where[n_where:]
        del query.where[n_where:]
        query.where.append("NOT (" + " AND ".join(f"({c})" for c in added) + ")")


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

_PEOPLE_FIELDS = ("sender_text", "recipients_text")     # where a word is a name, never a plural

SORTS = {
    "newest": "i.date DESC, i.id DESC",
    "oldest": "i.date ASC, i.id ASC",
    "sender": "lower(i.sender_name) ASC, i.date DESC, i.id DESC",
    "subject": "lower(i.subject) ASC, i.date DESC, i.id DESC",
    "largest": "i.size DESC, i.date DESC, i.id DESC",
    "attachments": "i.att_count DESC, i.date DESC, i.id DESC",
    "conversation": "i.thread_size DESC, i.thread_key, i.date DESC, i.id DESC",
}

UNREAD_TYPES = "('mail','meeting','post','report')"

_TOKEN = re.compile(r'(-?)(?:([a-zA-Z]+):)?(?:"([^"]*)"|(\S+))')
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


@dataclass
class Query:
    where: list[str] = field(default_factory=list)
    params: list = field(default_factory=list)
    match: str | None = None
    exclude_match: str | None = None
    # the words in:attachments searches in attachment text (an FTS expression for ix.fts_att), or None
    att_match: str | None = None
    # For "best match" only (rank_sql), never for which emails match: each searched word as a whole word (no
    # prefix star), and the plain words in the order typed (a phrase, a person's name)
    rank_words: list[str] = field(default_factory=list)
    words: list[str] = field(default_factory=list)
    # the query looks inside the items (words, skills, attachment text, resumes, recipients), so an email attached
    # to another is a result of its own; filters alone (dates, type, read, folder) list top-level items only
    searched: bool = False


# ---------------------------------------------------------------------------------------------- the user's days
# The search box reads dates as the user's own days, as the list shows them (the browser's time zone): an email sent
# at 9 PM in New York on May 31 is May 31, not the UTC June 1. The browser sends its zone's name (tzname, so daylight
# saving is read for each date as the list reads it) and its offset now (tz, minutes east of UTC, as the Ask reads
# days), used when this Python has no zone data. With neither, days are UTC days as stored. All-day calendar items
# are stored as midnight UTC of their day and stay on that day.
_UTC_NAMES = frozenset({"utc", "etc/utc", "etc/uct", "uct", "gmt", "etc/gmt", "zulu", "etc/zulu", "universal",
                        "etc/universal", "greenwich", "etc/greenwich"})
_ZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+-]{0,40}(?:/[A-Za-z0-9_+-]{1,40}){0,3}")
_OFFSET = re.compile(r"[+-]\d{1,4}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_ONE_DAY = timedelta(days=1)


@functools.lru_cache(maxsize=64)
def _tzinfo(key: str):
    """A zone key ("America/New_York", or "-240": minutes east of UTC) as a tzinfo; None when unusable."""
    if _OFFSET.fullmatch(key):
        n = textutil.tz_minutes(int(key))
        return timezone(timedelta(minutes=n)) if n else None
    if ZoneInfo is None or not _ZONE_NAME.fullmatch(key):
        return None
    try:
        return ZoneInfo(key)
    except Exception:        # unknown name, or no zone data on this computer
        return None


def zone_of(params: dict) -> str | None:
    """The user's time zone as the request gives it (tzname, else tz), as a key for box_day; None for UTC."""
    name = str(params.get("tzname") or "").strip()
    if name.lower() in _UTC_NAMES:
        return None
    if name and _tzinfo(name) is not None:
        return name
    raw = params.get("tz")
    try:
        n = textutil.tz_minutes(int(str(raw).strip())) if raw not in (None, "", True, False) else 0
    except ValueError:
        n = 0
    return f"{n:+d}" if n else None


def box_day(iso, all_day, key) -> str:
    """An item's day ("YYYY-MM-DD") in the zone `key`, "" when it has no date. All-day items keep their stored day."""
    s = str(iso or "").strip()
    try:
        day = date.fromisoformat(s[:10])
    except ValueError:
        return ""
    tz = None if all_day or not key else _tzinfo(str(key))
    if tz is None or len(s) < 16 or s[10] not in "T ":
        return day.isoformat()
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return day.isoformat()
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(tz).date().isoformat()


def day_function(conn: sqlite3.Connection) -> None:
    """box_day(date, all_day, zone) for the SQL of build(): call on a connection before running it."""
    conn.create_function("box_day", 3, box_day, deterministic=True)


def _day_range(first: date | None, end: date | None, zone: str) -> tuple[str, list]:
    """Items on the user's days [first, end). A zone moves a day by at most 14 hours, so only items within a day of
    an edge are read one by one (box_day); the rest are decided by the stored UTC date (which the date index reads)."""
    where: list[str] = []
    args: list = []
    if first is not None:
        where.append("i.date >= ? AND (i.date >= ? OR box_day(i.date, i.all_day, ?) >= ?)")
        args += [(first - _ONE_DAY).isoformat(), (first + _ONE_DAY).isoformat(), zone, first.isoformat()]
    if end is not None:
        where.append("i.date < ? AND i.date > '' AND (i.date < ? OR box_day(i.date, i.all_day, ?) < ?)")
        args += [(end + _ONE_DAY).isoformat(), (end - _ONE_DAY).isoformat(), zone, end.isoformat()]
    return "(" + " AND ".join(where) + ")", args


def _span(value: str) -> tuple[date, date] | None:
    """The days a year ("2024"), a month ("2024-03") or a day ("2024-03-31") covers: [first, end). None for no date,
    or one so far out (years 1 and 9999) that a day either side of it is no date."""
    try:
        if re.fullmatch(r"\d{4}", value):
            first = date(int(value), 1, 1)
            end = date(first.year + 1, 1, 1)
        elif re.fullmatch(r"\d{4}-\d{2}", value):
            first = date(int(value[:4]), int(value[5:]), 1)
            end = (first + timedelta(days=31)).replace(day=1)
        elif _DAY.fullmatch(value):
            first = date.fromisoformat(value)
            end = first + _ONE_DAY
        else:
            return None
        first - _ONE_DAY, end + _ONE_DAY       # noqa: B018 - both edges have a day around them
    except (ValueError, OverflowError):
        return None
    return first, end


def _days_cond(fld: str, value: str, zone: str | None, query: Query) -> bool:
    """after:, before:, year: and month: (typed, or the sidebar's) on the user's days. False when there is no zone
    or the value is no date (the caller then compares the stored UTC dates as before)."""
    span = _span(value) if zone else None
    if span is None:
        return False
    first, end = span
    sql, args = _day_range(first if fld != "before" else None,
                           first if fld == "before" else None if fld == "after" else end, zone)
    query.where.append(sql)
    query.params.extend(args)
    return True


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


# Words ending in s whose other word means something else, or that have none
_NO_SINGULAR = frozenset({"news", "goods", "means", "customs", "series", "species", "lens", "does", "goes", "always",
                          "perhaps", "sometimes", "besides", "towards", "regards", "thanks"})


def _used_as_name(db: sqlite3.Connection, word: str) -> bool:
    """Whether the mailbox writes the word as a person's name: a word of a known person's name, and in a third or more
    of its emails it stands in who sent or received them ("William"). "Invoice" of a sender called "Invoice Desk" is
    in hundreds of emails that are about invoices."""
    if not _name_words(db, [word]):
        return False
    q = _fts_term(word, True)
    n, people = (db.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH ?", (m,)).fetchone()[0]
                 for m in (q, f"{_PEOPLE_COLS} : {q}"))
    return 3 * people >= n


def singular(db: sqlite3.Connection, word: str, *, has_index: bool) -> list[str]:
    """The singular a plural word is also searched as ("resumes": resume), so both find the same emails: a word already
    finds the longer words it starts, and without this "resumes" found 16 emails of a mailbox where "resume" finds
    1,049. Never where that would find another person: "Williams" is no plural of William, nor is a capitalised word
    of somebody's name (Banks)."""
    w = word.lower()
    if len(w) < 4 or not w.isalpha() or not w.endswith("s") or w.endswith(("ss", "us", "is")) or w in _NO_SINGULAR:
        return []
    ones = [w[:-1]]
    if w.endswith("ies") and len(w) > 4:
        ones = [w[:-3] + "y", w[:-1]]
    elif w.endswith(("ses", "xes", "zes", "ches", "shes")):
        ones = [w[:-1], w[:-2]]
    ones = [o for o in ones if len(o) >= 3]
    if has_index and (any(_used_as_name(db, o) for o in ones) or (word[0].isupper() and _used_as_name(db, w))):
        return []
    return ones


PREPARING = "Skill and attachment search are still being prepared for this mailbox."
_ATTACHMENT_WORDS = ("attachments", "attachment")
# Items with an attachment whose text (or file name) matches an FTS expression in the question index.
_ATT_MATCH = ("SELECT a.item_id FROM attachments a WHERE a.blob IN (SELECT t.blob FROM ix.att_text t "
              "WHERE t.rowid IN (SELECT rowid FROM ix.fts_att WHERE fts_att MATCH ?))")
_ATT_ANY = ("SELECT a.item_id FROM attachments a WHERE a.blob IN (SELECT t.blob FROM ix.att_text t "
            "WHERE t.status IN ('ok','truncated'))")


def _skill_cond(family: str, neg: bool, attachments_only: bool, query: Query) -> None:
    query.searched |= not neg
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


def parse_search(q: str, query: Query, *, has_index: bool = False, zone: str | None = None,
                 db: sqlite3.Connection | None = None) -> None:
    """Turn the search box text into an FTS5 MATCH expression plus SQL filters.

    With the question index attached (has_index): skill:<name> finds emails tagged with that skill;
    in:attachments searches the plain words in attachment text; a plain C#, C++, .NET or Node.js is searched
    as that skill (the plain index cannot see the symbols); and "java" no longer matches "javascript".
    zone (zone_of): after:, before: and year: are the user's days (box_day must be on the connection).
    db: the mailbox, so that a plural finds its singular too (singular)."""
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
    exact: list[str | None] = []        # each of positives without the stars bare words get (None: it has none)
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
            query.searched |= not neg
            query.where.append(f"NOT ({cond})" if neg else cond)
            continue
        if fld in ("cc", "bcc") and not in_or_group and _recipient_cond(fld, value, phrase is not None, bool(neg),
                                                                        query):
            query.searched |= not neg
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
        n_where = len(query.where)
        if (fld in ("before", "after") and _DATE.match(value) or fld == "year" and value.isdigit()) \
                and _days_cond(fld, value, zone, query):
            _negate_since(query, n_where, neg)
            continue
        if fld in ("before", "after") and _DATE.match(value):
            if fld == "before":
                query.where.append("i.date < ?")
                query.params.append(value)
            else:
                query.where.append("i.date >= ?")
                query.params.append(value)
            _negate_since(query, n_where, neg)
            continue
        if fld == "year" and value.isdigit():
            query.where.append("substr(i.date,1,4) = ?")
            query.params.append(value)
            _negate_since(query, n_where, neg)
            continue
        kind_word = _TYPE_ALIASES.get(value.lower(), value.lower())
        if fld in ("type", "kind") and kind_word in TYPE_GROUPS:
            types = TYPE_GROUPS[kind_word]
            query.where.append(f"i.item_type IN ({','.join('?' * len(types))})")
            query.params.extend(types)
            _negate_since(query, n_where, neg)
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
            _negate_since(query, n_where, neg)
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
        one = singular(db, value, has_index=has_index) if db is not None and not neg and term.endswith("*") \
            and col not in _PEOPLE_FIELDS else []
        if one:
            term = "(" + " OR ".join([term, *(_fts_term(o, True) for o in one)]) + ")"
        expr = f"{col} : {term}" if col else term
        # the same term as a whole word, for "best match" only: "ben" before Bench and Benhamou (ben* finds all)
        bare = _fts_term(value, True) if one or term.endswith("*") else None
        whole = None if bare is None else f"{col} : {bare}" if col else bare
        # In attachment mode the plain words search attachment text; field terms (from:, subject:) still
        # search the email. An OR only joins two terms that search the same place.
        target_pos, target_neg = (att_positives, att_negatives) if att_mode and not fld else (positives, negatives)
        if neg:
            target_neg.append(expr)
        elif pending_or and last_list is target_pos:
            if target_pos is positives and (exact[-1] is not None or whole is not None):
                exact[-1] = f"({exact[-1] or positives[-1]} OR {whole or expr})"
            target_pos[-1] = f"({target_pos[-1]} OR {expr})"
            pending_or = False
        else:
            target_pos.append(expr)
            if target_pos is positives:
                exact.append(whole)
                if not fld and phrase is None and not in_or_group:
                    query.words.append(value)
            pending_or = False
            last_list = target_pos
    if positives:
        query.match = " AND ".join(positives)
        query.rank_words = [e for e in exact if e is not None]
    if negatives:
        query.exclude_match = " OR ".join(negatives)
    query.searched |= att_mode
    if att_positives:
        query.att_match = " AND ".join(att_positives)
        query.where.append(f"i.id IN ({_ATT_MATCH})")
        query.params.append(query.att_match)
    elif att_mode:
        query.where.append(f"i.id IN ({_ATT_ANY})")
    if att_negatives:
        query.where.append(f"i.id NOT IN ({_ATT_MATCH})")
        query.params.append(" OR ".join(att_negatives))


def build(params: dict, *, has_index: bool = False, db: sqlite3.Connection | None = None) -> Query:
    """Build WHERE clauses from request parameters (all optional). has_index: the question index is
    attached to the connection as "ix" (indexdb.attach). With the user's time zone (tzname, tz) the dates are their
    own days: run the SQL on a connection with day_function."""
    query = Query()
    zone = zone_of(params)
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
    if params.get("year") and not (re.fullmatch(r"\d{4}", str(params["year"]))
                                   and _days_cond("year", str(params["year"]), zone, query)):
        query.where.append("substr(i.date,1,4) = ?")
        query.params.append(str(params["year"]))
    if params.get("month") and not (re.fullmatch(r"\d{4}-\d{2}", str(params["month"]))
                                    and _days_cond("month", str(params["month"]), zone, query)):
        query.where.append("substr(i.date,1,7) = ?")
        query.params.append(str(params["month"]))
    if params.get("after") and not (_DAY.fullmatch(str(params["after"]))
                                    and _days_cond("after", str(params["after"]), zone, query)):
        query.where.append("i.date >= ?")
        query.params.append(params["after"])
    if params.get("before") and not (_DAY.fullmatch(str(params["before"]))
                                     and _days_cond("before", str(params["before"]), zone, query)):
        query.where.append("i.date < ?")
        query.params.append(params["before"])
    if params.get("has_att") in ("1", 1, True, "true"):
        query.where.append("i.att_count > 0")
    if params.get("att_kind"):
        query.where.append("EXISTS (SELECT 1 FROM attachments a WHERE a.item_id = i.id AND a.inline = 0 AND a.kind = ?)")
        query.params.append(params["att_kind"])
    # Unread: the messages the count beside it counts (facets), so ticking it lists that many (a calendar item or a
    # contact has no unread state a person sets)
    for flag, cond in (("unread", f"i.is_read = 0 AND i.item_type IN {UNREAD_TYPES}"), ("flagged", "i.is_flagged = 1"),
                       ("important", "i.importance = 2"), ("recovered", "i.provenance = 'orphan'"),
                       ("damaged", "i.damaged = 1")):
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
        parse_search(fitted_query(params["q"]), query, has_index=has_index, zone=zone, db=db)
        # Words also find an attached email (as its own result); filters alone ("year:2024", "is:unread") list
        # what the same filters chosen in the sidebar list, so the two counts agree
        if not (query.match or query.searched):
            query.where[0] = "i.parent_item_id IS NULL"
    return query


MAX_QUERY = 500          # characters of a search: a longer one is refused and said so, never cut without a word


def fitted_query(q) -> str:
    """The query with its spaces made single; SearchError when it is longer than MAX_QUERY (cutting it would search
    for something other than what was written, and say nothing)."""
    text = " ".join(str(q or "").replace("\0", " ").split())       # a NUL (pasted text can hold one) ends the text for SQLite
    if len(text) > MAX_QUERY:
        raise SearchError(f"the search is {len(text)} characters long; it can be at most {MAX_QUERY}: search for "
                          "fewer words (the ones that matter), or run several searches")
    return text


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


def ask_clause(q: str, *, has_index: bool, db: sqlite3.Connection | None = None) -> tuple[str, list]:
    """SQL "i.id IN (...)" for the emails the search box finds for `q`, run exactly as the search box runs it
    (an Ask's search, written by the AI from the question). Raises SearchError for a query it cannot read."""
    query = Query()
    parse_search(fitted_query(q), query, has_index=has_index, db=db)
    where, args = _where(query)
    return f"i.id IN (SELECT i.id FROM items i WHERE i.parent_item_id IS NULL AND {where})", args


def ask_check(q: str, *, has_index: bool = True) -> str:
    """The query as the search box reads it, or "" when it reads nothing (no word, no filter) or cannot be read."""
    text = " ".join(str(q or "").replace("\0", " ").split())
    if not text or len(text) > MAX_QUERY:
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


# bm25's weight for each fts column: subject, sender, recipients, body, attachment names, other fields
BM25 = "bm25(fts, 6.0, 4.0, 2.0, 1.0, 3.0, 2.0)"
_IN_FTS = "(i.id IN (SELECT rowid FROM fts WHERE fts MATCH ?))"
_PEOPLE_COLS = "{sender_text recipients_text}"


def _name_words(db: sqlite3.Connection, words: list[str]) -> list[str]:
    """The words that are a token of a known person's name (the index's people), lowercased."""
    out: list[str] = []
    for w in words[:4]:
        w = w.lower()
        if not re.fullmatch(r"[^\W\d_]{2,40}", w):
            continue
        try:
            if db.execute("SELECT 1 FROM ix.people WHERE kind <> 'role' AND ' ' || name_key || ' ' LIKE ? LIMIT 1",
                          (f"% {w} %",)).fetchone() is not None:
                out.append(w)
        except sqlite3.Error:
            return []
    return out


def rank_sql(db: sqlite3.Connection, query: Query, *, has_index: bool = False) -> tuple[str, list]:
    """ORDER BY for "best match" over `query`'s matches (the caller adds its date order after it), and its
    arguments, which come after the WHERE's. The emails found and their count never change; only the order:
      1. the most words found as whole words: "ben" (Ben Ortiz) before Bench and Benhamou, which ben* also finds;
      2. two or more words found together as typed ("offer letter", "Ravi Kumar");
      3. a person's name (a word of a name the index knows) found in who sent it or whom it was sent to;
      4. bm25, the subject and the people weighing most.
    Shared by the search box (list_items) and the Ask's search tool."""
    parts: list[str] = []
    args: list = []
    words = query.rank_words[:8]
    if words:
        parts.append("(" + " + ".join([_IN_FTS] * len(words)) + ") DESC")
        args += words
    plain = [w for w in query.words if _fts_term(w, True)][:8]
    if len(plain) >= 2:
        parts.append(f"{_IN_FTS} DESC")
        args.append(_fts_term(" ".join(plain), True))
    names = _name_words(db, plain) if has_index and plain else []
    if names:
        parts.append(f"{_IN_FTS} DESC")
        args.append(f"{_PEOPLE_COLS} : (" + " AND ".join(_fts_term(w, True) for w in names) + ")")
    parts.append(BM25)
    return ", ".join(parts), args


def list_items(db: sqlite3.Connection, params: dict, offset: int = 0, limit: int = 100) -> dict:
    has_index = indexdb.has_index(db)
    query = build(params, has_index=has_index, db=db)
    day_function(db)
    where, args = _where(query)
    sort = params.get("sort") or ("relevance" if query.match else "newest")
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    jwhere, jargs = _where(query, include_match=False)
    try:
        total = db.execute(f"SELECT COUNT(*) FROM items i WHERE {where}", args).fetchone()[0]
        if sort == "relevance" and query.match:
            rank, rargs = rank_sql(db, query, has_index=has_index)
            sql = f"""SELECT {LIST_COLUMNS},
                        snippet(fts, 3, char(2), char(3), ' … ', 14) AS snip
                      FROM fts JOIN items i ON i.id = fts.rowid
                      WHERE fts MATCH ? AND {jwhere}
                      ORDER BY {rank}, i.date DESC LIMIT ? OFFSET ?"""
            rows = db.execute(sql, [query.match, *jargs, *rargs, limit, offset]).fetchall()
        else:
            order = SORTS.get(sort, SORTS["newest"])
            if query.match:
                sql = f"""SELECT {LIST_COLUMNS}, snippet(fts, 3, char(2), char(3), ' … ', 14) AS snip
                          FROM fts JOIN items i ON i.id = fts.rowid
                          WHERE fts MATCH ? AND {jwhere} ORDER BY {order} LIMIT ? OFFSET ?"""
                rows = db.execute(sql, [query.match, *jargs, limit, offset]).fetchall()
            else:
                # which ones first, then what is shown of them: far down a list of 300,000 everything before them was fetched too
                sql = f"""SELECT {LIST_COLUMNS}, NULL AS snip FROM items i WHERE i.id IN
                          (SELECT i.id FROM items i WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?) ORDER BY {order}"""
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


# An item's year, on the user's days with a zone: only an item within a day of New Year is read one by one
# (a zone moves a time by at most 14 hours)
_YEAR_IN_ZONE = ("CASE WHEN substr(i.date,6,5) BETWEEN '01-02' AND '12-30' THEN substr(i.date,1,4) "
                 "ELSE substr(box_day(i.date, i.all_day, ?),1,4) END")


_COUNTED = ", ".join("i." + c for c in (
    "id", "item_type", "date", "all_day", "sender_email", "sender_name", "sender_domain", "tags", "topics", "categories",
    "direction", "att_count", "is_read", "is_flagged", "importance", "dup_of", "provenance"))


def facets(db: sqlite3.Connection, params: dict) -> dict:
    """The counts beside the filters. Each is the number of items the list shows when that filter is chosen too
    (the same rules, the user's days for the years)."""
    has_index = indexdb.has_index(db)
    query = build(params, has_index=has_index, db=db)
    day_function(db)
    zone = zone_of(params)
    where, args = _where(query)
    # The items are found once and what is counted of them kept beside the connection (a temporary table: the mailbox
    # is not written): every count below read the whole mailbox again, ten times for one search.
    db.execute("DROP TABLE IF EXISTS temp.counted")
    try:
        db.execute(f"CREATE TEMP TABLE counted AS SELECT {_COUNTED} FROM items i WHERE {where}", args)
    except sqlite3.OperationalError:            # a search the index cannot read: nothing to count (the list says so)
        db.execute("CREATE TEMP TABLE counted AS SELECT " + _COUNTED + " FROM items i WHERE 0")

    def rows(sql, pre=()):
        try:
            return db.execute(sql, [*pre]).fetchall()
        except sqlite3.OperationalError:
            return []

    base = "FROM temp.counted i WHERE 1"
    out: dict = {}
    out["types"] = {r[0]: r[1] for r in rows(f"SELECT i.item_type, COUNT(*) {base} GROUP BY 1")}
    year = _YEAR_IN_ZONE if zone else "substr(i.date,1,4)"
    out["years"] = [[r[0], r[1]] for r in rows(
        f"SELECT {year} y, COUNT(*) {base} AND i.date IS NOT NULL GROUP BY 1 ORDER BY 1 DESC",
        pre=[zone] if zone else [])]
    out["senders"] = [{"email": r[0], "name": r[1], "count": r[2]} for r in rows(
        f"""SELECT CASE WHEN i.sender_email <> '' THEN i.sender_email ELSE i.sender_name END k,
                   MAX(i.sender_name), COUNT(*) n {base} AND (i.sender_email <> '' OR i.sender_name <> '')
                   AND i.item_type IN ('mail','meeting','post','report')
            GROUP BY 1 ORDER BY n DESC LIMIT 15""")]
    out["domains"] = [[r[0], r[1]] for r in rows(
        f"SELECT i.sender_domain, COUNT(*) n {base} AND i.sender_domain <> '' GROUP BY 1 ORDER BY n DESC LIMIT 12")]
    for name, col in (("tags", "tags"), ("topics", "topics"), ("categories", "categories")):
        out[name] = [[r[0], r[1]] for r in rows(
            f"SELECT j.value, COUNT(*) n FROM temp.counted i, json_each(i.{col}) j GROUP BY 1 ORDER BY n DESC LIMIT 20")]
    out["att_kinds"] = [[r[0], r[1]] for r in rows(
        f"""SELECT a.kind, COUNT(DISTINCT a.item_id) n FROM attachments a
            WHERE a.inline = 0 AND a.item_id IN (SELECT id FROM temp.counted) GROUP BY 1 ORDER BY n DESC""")]
    out["direction"] = {r[0]: r[1] for r in rows(f"SELECT i.direction, COUNT(*) {base} AND i.direction <> '' GROUP BY 1")}
    flags = rows(f"""SELECT SUM(i.att_count > 0), SUM(i.is_read = 0 AND i.item_type IN {UNREAD_TYPES}),
                            SUM(i.is_flagged), SUM(i.importance = 2), SUM(i.dup_of IS NOT NULL),
                            SUM(i.provenance = 'orphan'), COUNT(*) {base}""")
    if flags:
        f = flags[0]
        out["flags"] = {"has_att": f[0] or 0, "unread": f[1] or 0, "flagged": f[2] or 0, "important": f[3] or 0,
                        "duplicates": f[4] or 0, "recovered": f[5] or 0}
        out["total"] = f[6] or 0
        if params.get("hide_dups") in ("1", 1, True, "true"):
            # while they are hidden: the copies it hides (never 0 beside a toggle that is hiding some)
            shown = build({k: v for k, v in params.items() if k != "hide_dups"}, has_index=has_index)
            swhere, sargs = _where(shown)
            try:
                out["flags"]["duplicates"] = db.execute(
                    f"SELECT COUNT(*) FROM items i WHERE {swhere} AND i.dup_of IS NOT NULL", sargs).fetchone()[0] or 0
            except sqlite3.OperationalError:
                pass
    return out


def overview(db: sqlite3.Connection, params: dict | None = None) -> dict:
    """Numbers for the mailbox overview page. params: the user's time zone (tzname, tz), for the months."""
    def q(sql, *a):
        return db.execute(sql, a).fetchall()
    top = "parent_item_id IS NULL"
    zone = zone_of(params or {})
    day_function(db)
    # a month on the user's days, as the month filter a bar sets reads it (only days 1 and 28-31 read one by one)
    month = ("CASE WHEN substr(date,9,2) BETWEEN '02' AND '27' THEN substr(date,1,7) "
             "ELSE substr(box_day(date, all_day, ?),1,7) END") if zone else "substr(date,1,7)"
    mail = ",".join(f"'{t}'" for t in TYPE_GROUPS["mail"])
    return {
        # the emails a bar's click lists (that month, type email): the same types as the "emails" total
        "by_month": [[r[0], r[1]] for r in q(
            f"SELECT {month} m, COUNT(*) FROM items WHERE {top} AND date IS NOT NULL "
            f"AND item_type IN ({mail}) GROUP BY 1 ORDER BY 1", *([zone] if zone else []))],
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
