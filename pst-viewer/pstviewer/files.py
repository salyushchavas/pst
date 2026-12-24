"""Lists of attachments, found and listed straight from the mailbox with no AI: "resumes we received from Rhea",
"PDFs from 2024", "attachments named invoice", "files that mention java", "the resume of Priya Sharma".

One row is one attachment of one email (the same file sent twice is two rows, each with its own email). Who,
which way and when are the email's, read as a list of emails reads them (mails.py); the kinds of file, the
words of its name and the words in it are the attachment's. Words to find are looked for in the file first (its
name and its text); only when no file holds them are the files of the emails that mention them listed, and the
answer says so."""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import sqlite3

from . import indexdb, mails, people
from .askstore import ItemMeta, Plan, Row
from .textutil import email_day

log = logging.getLogger("pstviewer.ask")

MAX_FILES = 20_000            # rows kept (newest first); the count is still the whole count

FILE_COLUMNS = (
    ("file", "File", "file", False),
    ("type", "Type", "file_type", False),
    ("size", "Size", "file_size", False),
    ("date", "Date", "email_date", False),
    ("direction", "Sent or received", "direction", False),
    ("from", "From", "from", False),
    ("to", "To", "to", False),
    ("subject", "Email subject", "subject", False),
    ("found", "Words found in", "found_in", True),
    ("folder", "Folder", "folder", True),
)

# The kinds of file a question can name, each with the SQL that picks them (a = attachments, t = ix.att_text).
_EXTS = {
    "pdf": ("pdf",),
    "word": ("doc", "docx", "docm", "dot", "dotx", "rtf", "odt"),
    "excel": ("xls", "xlsx", "xlsm", "xlsb", "csv", "ods"),
    "powerpoint": ("ppt", "pptx", "pps", "ppsx", "odp"),
    "image": ("jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff", "heic", "webp", "svg"),
    "archive": ("zip", "rar", "7z", "gz", "tar", "tgz"),
    "text": ("txt", "md", "log"),
    "calendar": ("ics", "vcs"),
}
KINDS = (*_EXTS, "email", "resume", "tracker")
KIND_NAMES = {"pdf": ("PDF", "PDFs"), "word": ("Word file", "Word files"), "excel": ("Excel file", "Excel files"),
              "powerpoint": ("PowerPoint file", "PowerPoint files"), "image": ("picture", "pictures"),
              "archive": ("zip file", "zip files"), "text": ("text file", "text files"),
              "calendar": ("calendar file", "calendar files"), "email": ("attached email", "attached emails"),
              "resume": ("resume", "resumes"), "tracker": ("tracker", "trackers")}
_RESUME_NAME = r"(?:^|[^a-z])(?:resume|résumé|cv|curriculum|biodata|profile)(?:[^a-z]|$)"
_TRACKER_NAME = r"(?:^|[^a-z])tracker"


def file_columns() -> list[dict]:
    return [{"key": k, "label": label, "field": field, "hidden": hidden} for k, label, field, hidden in FILE_COLUMNS]


def type_name(ext: str | None, embedded: bool = False) -> str:
    """"PDF", "Word", "Excel", "Picture", "Email" ..., or the extension in capitals."""
    if embedded:
        return "Email"
    e = (ext or "").lower()
    for kind, exts in _EXTS.items():
        if e in exts:
            return {"pdf": "PDF", "word": "Word", "excel": "Excel" if e != "csv" else "CSV",
                    "powerpoint": "PowerPoint", "image": "Picture", "archive": "Zip", "text": "Text",
                    "calendar": "Calendar"}[kind]
    if e in ("msg", "eml"):
        return "Email"
    return e.upper() or "File"


def size_text(n: int | None) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} bytes" if n != 1 else "1 byte"
    for unit in ("KB", "MB", "GB"):
        n /= 1024
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if n >= 10 else f"{n:.1f} {unit}"
    return f"{n:.0f} GB"


# What a file is about (a resume, a tracker) and what kind of file it is (a PDF, a Word file) are two different
# things: "resume pdfs" are the resumes that are PDFs, "pdfs and word files" either kind.
_ROLE_KINDS = ("resume", "tracker")


def _kind_sql(kinds: list[str]) -> tuple[str, list]:
    """One SQL condition: the attachment is one of the kinds of file named and one of the roles named (each
    either, when both are named: "resume pdfs" are resumes that are PDFs)."""
    where, args = [], []
    for group in ([k for k in kinds if k not in _ROLE_KINDS], [k for k in kinds if k in _ROLE_KINDS]):
        sql, more = _kinds_any(group)
        if sql:
            where.append(sql)
            args += more
    return " AND ".join(where), args


def _kinds_any(kinds: list[str]) -> tuple[str, list]:
    parts, args = [], []
    for k in kinds:
        if k in _EXTS:
            parts.append(f"lower(a.ext) IN ({','.join('?' * len(_EXTS[k]))})")
            args += list(_EXTS[k])
        elif k == "email":
            parts.append("(a.embedded_item_id IS NOT NULL OR lower(a.ext) IN ('msg', 'eml'))")
        elif k == "resume":
            parts.append("(t.is_resume = 1 OR files_re(?, a.filename))")
            args.append(_RESUME_NAME)
        elif k == "tracker":
            parts.append("(t.is_tracker = 1 OR files_re(?, a.filename))")
            args.append(_TRACKER_NAME)
    return ("(" + " OR ".join(parts) + ")" if parts else ""), args


def _functions(conn) -> None:
    def files_re(pattern, text):
        return bool(text) and re.search(pattern, str(text).lower()) is not None
    conn.create_function("files_re", 2, files_re, deterministic=True)
    # SQLite's lower() only knows A to Z: "MÜLLER" would never be found as "müller"
    conn.create_function("files_fold", 1, lambda x: str(x).casefold() if x is not None else None,
                         deterministic=True)
    mails._day_function(conn)


def _name_sql(words: list[str], *, any_of: bool = False) -> tuple[list[str], list]:
    """Each word (or phrase) in the file's name, in any case; "_", "-" and "." count as spaces. any_of: one of
    them is enough ("named resume or tracker")."""
    where, args = [], []
    for w in words:
        typed = re.sub(r"[\s_.-]+", " ", w.casefold()).strip()
        if typed:
            where.append("(' ' || replace(replace(replace(files_fold(a.filename), '_', ' '), '-', ' '), '.', ' ') "
                         "|| ' ') LIKE ? ESCAPE '\\'")
            args.append("%" + typed.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    if any_of and len(where) > 1:
        where = ["(" + " OR ".join(where) + ")"]
    return where, args


def _in_file_sql(expr: str) -> tuple[str, list]:
    """The words are in the attachment itself: its name or the text read from it (ix.fts_att)."""
    return ("a.blob IN (SELECT t2.blob FROM ix.att_text t2 WHERE t2.rowid IN "
            "(SELECT rowid FROM ix.fts_att WHERE fts_att MATCH ?))"), [expr]


def _att_terms(words: list[str], *, any_of: bool = False) -> str | None:
    """mails._terms for the attachments' own search (columns filename and text only). any_of: one of the words
    is enough ("java or python")."""
    if not any_of or len(words) < 2:
        return mails._terms(words)
    parts = [t for t in (mails._terms([w]) for w in words) if t]
    return "(" + " OR ".join(parts) + ")" if len(parts) > 1 else (parts[0] if parts else None)


def file_rows(conn, plan: Plan, *, tz_min: int = 0, typo: bool = True) -> dict:
    """The attachments a files plan asks for, newest first. Returns {"rows", "metas", "count", "distinct",
    "who", "also_found", "not_found", "as_word", "in_email", "cut", "first_day", "did_you_mean", "kinds"}."""
    sent = mails._sent_sql(conn)
    _functions(conn)
    who, pids, also, not_found, as_word, did_you_mean = None, [], [], None, "", None
    view = dataclasses.replace(plan, extra_terms=[])     # who, which way, when: as a list of emails reads them
    if plan.person:
        who, pids, also = mails._who(conn, plan.person)
        if not pids:
            who, not_found = None, plan.person
            if re.fullmatch(r"[A-Za-z][A-Za-z' -]*", plan.person.strip()):
                as_word = plan.person.strip()        # "resumes from felix": the files that name Felix
            did_you_mean = mails._close_person(conn, plan.person)
        elif mails._is_owner(conn, who):
            # "files from dana", Dana owning this mailbox: the ones we sent; "files to dana": the ones we got;
            # "files with dana": every one
            view.direction = {"received": "sent", "sent": "received"}.get(plan.direction, "any")
            who, pids, also = None, [], []
        else:
            exact = mails._exact_address(plan.person)
            if exact:
                only = [pid for pid, email in mails._emails_of(conn, pids) if email == exact]
                pids = only or pids
    where, args = mails._conditions(conn, view, pids, "", sent, tz_min, bare=False)
    where.append("a.inline = 0")
    kinds = [k for k in (getattr(plan, "file_kinds", None) or []) if k in KINDS]
    ksql, kargs = _kind_sql(kinds)
    if ksql:
        where.append(ksql)
        args += kargs
    nw, na = _name_sql(list(getattr(plan, "name_terms", None) or []), any_of=bool(getattr(plan, "any_names", False)))
    where += nw
    args += na
    folder = " ".join(str(getattr(plan, "folder", "") or "").casefold().split())
    if folder:
        # "in the inbox": that folder and the folders inside it, by the last part of the folder's path
        where.append("(files_fold(coalesce(fo.name, '')) LIKE ? ESCAPE '\\' OR files_fold(coalesce(fo.path, '')) "
                     "LIKE ? ESCAPE '\\')")
        esc = folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        args += [f"%{esc}%", f"%/{esc}%"]
    words = [*(plan.extra_terms or []), *([as_word] if as_word else [])]
    any_words = bool(getattr(plan, "any_terms", False)) and not as_word
    in_email = False
    count, found = 0, []
    try:
        expr = _att_terms(words, any_of=any_words) if words else None
        if expr:
            fsql, fargs = _in_file_sql(expr)
            count = _count(conn, where + [fsql], args + fargs)
            if count:
                where, args = where + [fsql], args + fargs
            else:
                # no file holds the words: the files of the emails that mention them, said so
                in_email = True
                where = where + ["i.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)"]
                args = args + [expr]
                count = _count(conn, where, args)
        else:
            count = _count(conn, where, args)
        found = _select(conn, where, args, sent, limit=MAX_FILES) if count else []
        distinct = int(conn.execute(f"SELECT COUNT(DISTINCT coalesce(a.blob, 'e' || a.embedded_item_id, 'a' || a.id)) "
                                    f"{_FROM} WHERE {' AND '.join(where)}", args).fetchone()[0]) if count else 0
    except sqlite3.OperationalError as e:            # a search expression FTS cannot read
        log.info("file list search failed: %s", type(e).__name__)
        found, count, distinct = [], 0, 0
    if not count and did_you_mean and typo:
        # "resumes from tarq": no one is called that and no file or email names it, but one person's name is
        # one or two letters from it (Tariq): theirs are listed, and the answer says so (the plan too)
        typed = plan.person
        plan.person = did_you_mean.get("email") or did_you_mean.get("name") or typed
        again = file_rows(conn, plan, tz_min=tz_min, typo=False)
        if again.get("who") and again.get("count"):
            again["typo_of"] = typed
            return again
        plan.person = typed
    rows, metas = _rows(conn, found, tz_min, words, in_email, any_words)
    return {"rows": rows, "metas": metas, "count": count, "distinct": distinct, "who": who,
            "also_found": also, "not_found": not_found, "as_word": as_word, "in_email": in_email,
            "cut": count > len(found), "first_day": (mails.mailbox_dates(conn) or {}).get("date_from") or "",
            "did_you_mean": did_you_mean, "kinds": kinds, "direction": view.direction,
            "owner": indexdb.owner(conn).get("email") or ""}


_FROM = ("FROM attachments a JOIN items i ON i.id = a.item_id "
         "LEFT JOIN ix.att_text t ON t.blob = a.blob LEFT JOIN folders fo ON fo.id = i.folder_id")


def _count(conn, where: list[str], args: list) -> int:
    return int(conn.execute(f"SELECT COUNT(*) {_FROM} WHERE {' AND '.join(where)}", args).fetchone()[0])


def _select(conn, where: list[str], args: list, sent: str, *, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        f"""SELECT a.id AS att_id, a.filename, a.ext, a.size, a.blob, a.embedded_item_id, a.position,
                   t.status AS read_status, i.id, i.date, i.sender_name, i.sender_email, i.to_text, i.subject,
                   fo.path AS folder, CASE WHEN {sent} THEN 1 ELSE 0 END AS mine
            {_FROM} WHERE {' AND '.join(where)}
            ORDER BY i.date DESC, i.id DESC, a.position LIMIT {int(limit)}""", args).fetchall()


def _where_found(conn, r: sqlite3.Row, words: list[str], in_email: bool, any_words: bool = False) -> str:
    if not words:
        return ""
    if in_email:
        return "The email"
    name = re.sub(r"[_.\-]+", " ", (r["filename"] or "").casefold())
    hits = [any(f in name.split() for f in mails._forms(w)) or (" " in w and w.casefold() in name) for w in words]
    if any(hits) if any_words else all(hits):
        return "The file name"
    return "The file"


def _rows(conn, picked: list[sqlite3.Row], tz_min: int, words: list[str], in_email: bool, any_words: bool = False
          ) -> tuple[list[Row], list[ItemMeta]]:
    rows: list[Row] = []
    for r in picked:
        src = [{"item_id": r["id"]}]
        day = email_day(r["date"], tz_min)
        embedded = r["embedded_item_id"] is not None
        name = (r["filename"] or "").strip() or ("attached email" if embedded else f"attachment {r['position'] + 1}")
        file_cell = {"v": name, "norm": None, "src": src, "also": [], "flag": "ok", "att": int(r["att_id"])}
        if not r["blob"] and not embedded:
            file_cell.pop("att")              # not stored inside the mailbox: nothing to download
        cells = {
            "file": file_cell,
            "type": people._cell(type_name(r["ext"], embedded), None, src),
            "size": {"v": size_text(r["size"]), "norm": int(r["size"] or 0), "src": src, "also": [], "flag": "ok"},
            "date": people._cell(day, day or None, src),
            "direction": people._cell("Sent" if r["mine"] else "Received", "sent" if r["mine"] else "received", src),
            "from": people._cell(people._addr(r["sender_name"], r["sender_email"]), None, src),
            "to": people._cell(mails._short(r["to_text"]), None, src),
            "subject": people._cell((r["subject"] or "").strip() or "(no subject)", None, src),
            "found": people._cell(_where_found(conn, r, words, in_email, any_words), None, src),
            "folder": people._cell(r["folder"] or "", None, src),
        }
        rows.append(Row(row_id=0, row_key=f"file:{int(r['att_id'])}", anchored=True,
                        info={"kind": "files", "cells": cells}))
    return rows, people.item_metas(conn, sorted({r["id"] for r in picked}))


# --------------------------------------------------------------------------------------------- the answer

def _what(info: dict, n: int) -> str:
    kinds = info.get("kinds") or []
    if len(kinds) == 1:
        one, many = KIND_NAMES[kinds[0]]
        return one if n == 1 else many
    if kinds:
        names = [KIND_NAMES[k][1] for k in kinds]
        return ("file" if n == 1 else "files") + f" ({', '.join(names[:-1])} or {names[-1]})"
    return "attachment" if n == 1 else "attachments"


def headline(info: dict, plan: Plan) -> str:
    """"12 resumes we received from Rhea Castellan <rhea@…> in 2024 (10 different files).", said plainly."""
    n = int(info.get("count") or 0)
    direction = info.get("direction") or plan.direction
    way = {"sent": " we sent", "received": " we received"}.get(direction, "")
    who = ""
    if info.get("who"):
        word = {"sent": "to", "received": "from"}.get(direction, "with")
        who = f" {word} {mails.who_text(info, plan)}"
    when = mails._when(plan, info.get("first_day") or "")
    folder = getattr(plan, "folder", "") or ""
    where = f" in the {folder} folder" if folder else ""
    bits = []
    names = list(getattr(plan, "name_terms", None) or [])
    if names:
        bits.append("named " + (" or " if getattr(plan, "any_names", False) else " and ").join(
            f"“{w}”" for w in names))
    words = list(plan.extra_terms or [])
    if info.get("as_word"):
        words.append(info["as_word"])
    join = " or " if getattr(plan, "any_terms", False) and not info.get("as_word") else " and "
    said = join.join(f"“{w}”" for w in words)
    if words and (not info.get("in_email") or not n):
        bits.append("that mention " + said)
    about = (", " if names and words else " ") + " ".join(bits) if bits else ""
    text = f"{n:,} {_what(info, n)}{way}{who}{where}{when}{about}." if n else \
        f"No {_what(info, 2)}{way}{who}{where}{when}{about} were found."
    if n and info.get("in_email"):
        text = (f"No file holds {said}; these {n:,} {_what(info, n)}{way}{who}{where}{when} are attached to "
                f"emails that mention {'them' if len(words) > 1 else 'it'}.")
    distinct = int(info.get("distinct") or 0)
    if n and distinct and distinct < n:
        text = text[:-1] + f" ({distinct:,} different file{'s' if distinct != 1 else ''}; some were sent more than once)."
    if info.get("not_found") and not info.get("as_word"):
        text += f" No one called {info['not_found']} was found in this mailbox."
    elif info.get("not_found"):
        text += (f" No one called {info['not_found']} sent or received an email here, so the files that name "
                 f"{info['not_found']} are listed.")
    if info.get("typo_of"):
        text += f" No one in this mailbox is called {info['typo_of']}, so these are for the closest name."
    if info.get("cut"):
        text += f" The newest {MAX_FILES:,} are listed."
    return text


def items_of(rows: list[dict]) -> list[int]:
    """The email ids of rows (their cells' sources), in order, each once."""
    seen: dict[int, None] = {}
    for r in rows:
        for cell in (r.get("cells") or {}).values():
            for s in (cell or {}).get("src") or []:
                if isinstance(s, dict) and isinstance(s.get("item_id"), int):
                    seen.setdefault(s["item_id"], None)
    return list(seen)


def atts_of(rows: list[dict]) -> list[int]:
    """The attachment ids of a list of files' rows (their File cells), in order, each once."""
    out: dict[int, None] = {}
    for r in rows:
        c = (r.get("cells") or {}).get("file") or {}
        if isinstance(c.get("att"), int):
            out.setdefault(c["att"], None)
    return list(out)


def missing_of(rows: list[dict]) -> list[str]:
    """The names of the listed files that are not stored inside the mailbox (no file to download)."""
    out = []
    for r in rows:
        c = (r.get("cells") or {}).get("file") or {}
        if c and not isinstance(c.get("att"), int):
            out.append(str(c.get("v") or "a file"))
    return out


def json_ids(ids: list[int]) -> str:
    return json.dumps(sorted({int(i) for i in ids}))
