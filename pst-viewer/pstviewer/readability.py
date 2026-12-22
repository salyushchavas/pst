"""What Ask could not read in a session, by reason: the attachments (and their emails) whose text the index does not
hold in full, so an answer can say "3 scanned PDFs and 12 pictures were not read" instead of leaving them out
quietly (requirement: whatever cannot be read is reported by count).

unreadable(conn) works on a mail.db connection with the index attached as "ix" (indexdb.open_mail). It counts
every attachment of the emails the index reads (indexdb.ELIGIBLE_SQL), not counting pictures shown inside email
bodies, which are counted on their own (inline_images). Each reason gives its number of attachments, distinct
files, emails, the file types, and the ids (attachments.id and items.id) so a tool can list or open them. No file
names or text are returned: the caller decides what to show.

Reasons, in the order they are reported:
  partly_read     the file was read, but files inside it (zip members, an attached email's attachments) were not
  partly_scanned  a PDF read in part: some of its pages are only a scanned picture, and no OCR read them
  truncated       read up to the index's size limit (the rest of the file is not in the index)
  scanned         a PDF or Word file of scanned pages: no text layer, and no OCR was available
  image           a picture: no OCR available (or OCR failed)
  empty           the file has no text at all
  locked          protected with a password
  aes_unreadable  encrypted in a way that cannot be read here
  unsupported     a kind of file no reader here opens
  too_large       over the size limits
  too_slow        reading took too long
  failed          damaged, or a reader failed
  rows_unlisted   a spreadsheet whose text was read but whose rows could not all be listed (sheet_tabs tab -1)
  attached_item   an attached Outlook item the mailbox reader could not open (no data was saved for it)
  linked_file     a link to a file stored elsewhere, not inside the mailbox
  no_data         an attachment with no data in the mailbox
  not_indexed     a file the index has no row for (an index built by an older version)
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from . import indexdb

REASONS = {
    "partly_read": "read in part: files inside it could not be read",
    "partly_scanned": "read in part: some pages are scanned pictures that were not read",
    "truncated": "read only up to the size limit",
    "scanned": "scanned pages with no text layer (no OCR available)",
    "image": "pictures (no OCR available)",
    "empty": "no text in the file",
    "locked": "protected with a password",
    "aes_unreadable": "encrypted in a way that cannot be read here",
    "unsupported": "a kind of file that cannot be read",
    "too_large": "too large to read",
    "too_slow": "took too long to read",
    "failed": "damaged or could not be read",
    "rows_unlisted": "spreadsheet rows that could not all be listed",
    "attached_item": "attached Outlook items that could not be opened",
    "linked_file": "links to files stored outside the mailbox",
    "no_data": "attachments with no data in the mailbox",
    "not_indexed": "files not yet in the index",
}
READ_STATUSES = ("ok",)
_EXT = re.compile(r"[a-z0-9]{1,10}")
_SHEET_FAILURES = ("locked", "aes_unreadable", "unsupported", "too_large", "failed", "too_slow")


def _reason(row: sqlite3.Row, has_ix: bool, rows_failed: set[str]) -> str | None:
    """The reason this attachment was not read in full, or None when it was."""
    if row["embedded_item_id"] is not None:
        return None                     # an attached email opened as an email of its own (read like any email)
    if row["blob"] is None:
        if row["method"] == "email":
            return "attached_item"
        if row["method"] not in ("file", "ole"):
            return "linked_file"
        return "no_data"
    status = row["status"] if has_ix else None
    if status is None:
        return "not_indexed"
    note = row["note"] or ""
    if status in ("ok", "truncated") and note.startswith("parts_unread"):
        return "partly_read"
    if status in ("ok", "truncated") and note.startswith("scanned_pages"):
        return "partly_scanned"
    if status == "ok":
        return "rows_unlisted" if row["blob"] in rows_failed else None
    return status if status in REASONS else "failed"


def _type(row: sqlite3.Row) -> str:
    """The attachment's type for the counts: its extension when it looks like one ("pdf"), "email" for an attached
    Outlook item (whose name is a subject, not a file name), else "(none)"."""
    if row["blob"] is None and row["method"] == "email":
        return "email"
    ext = (row["ext"] or "").lower().lstrip(".")
    return ext if _EXT.fullmatch(ext) else "(none)"


def unreadable(conn: sqlite3.Connection, *, max_ids: int | None = None) -> dict:
    """{"attachments", "files", "read_attachments", "unread_attachments", "inline_images": {"attachments",
    "emails"}, "reasons": [{"reason", "label", "attachments", "files", "emails", "types": {ext: n},
    "attachment_ids", "item_ids"}]}. Reasons with nothing in them are left out; ids are sorted and, with
    max_ids, at most that many per reason (the counts are always complete)."""
    has_ix = indexdb.has_index(conn)
    cols = "t.status AS status, t.note AS note" if has_ix else "NULL AS status, NULL AS note"
    join = " LEFT JOIN ix.att_text t ON t.blob = a.blob" if has_ix else ""
    rows_failed: set[str] = set()
    if has_ix and indexdb.has_sheets(conn):
        rows_failed = {r[0] for r in conn.execute(
            f"SELECT blob FROM ix.sheet_tabs WHERE tab = {indexdb.SHEET_FILE_TAB} AND status IN "
            f"({','.join('?' * len(_SHEET_FAILURES))})", _SHEET_FAILURES)}
    groups: dict[str, dict] = defaultdict(lambda: {"attachments": 0, "files": set(), "emails": set(),
                                                   "types": defaultdict(int), "attachment_ids": []})
    total = 0
    blobs: set[str] = set()
    inline = {"attachments": 0, "emails": set()}
    conn_rf = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(
            f"""SELECT a.id, a.item_id, a.blob, a.ext, a.method, a.inline, a.embedded_item_id, {cols}
                FROM attachments a JOIN items i ON i.id = a.item_id{join}
                WHERE {indexdb.eligible_sql('i')} ORDER BY a.id""")
        for row in cur:
            if row["inline"]:
                inline["attachments"] += 1
                inline["emails"].add(row["item_id"])
                continue
            total += 1
            if row["blob"]:
                blobs.add(row["blob"])
            reason = _reason(row, has_ix, rows_failed)
            if reason is None:
                continue
            g = groups[reason]
            g["attachments"] += 1
            if row["blob"]:
                g["files"].add(row["blob"])
            g["emails"].add(row["item_id"])
            g["types"][_type(row)] += 1
            g["attachment_ids"].append(int(row["id"]))
    finally:
        conn.row_factory = conn_rf
    reasons = []
    unread = 0
    for code, label in REASONS.items():
        g = groups.get(code)
        if not g:
            continue
        unread += g["attachments"]
        ids = sorted(g["attachment_ids"])
        items = sorted(g["emails"])
        reasons.append({"reason": code, "label": label, "attachments": g["attachments"], "files": len(g["files"]),
                        "emails": len(items), "types": dict(sorted(g["types"].items(), key=lambda kv: -kv[1])),
                        "attachment_ids": ids[:max_ids] if max_ids is not None else ids,
                        "item_ids": items[:max_ids] if max_ids is not None else items})
    return {"attachments": total, "files": len(blobs), "read_attachments": total - unread,
            "unread_attachments": unread,
            "inline_images": {"attachments": inline["attachments"], "emails": len(inline["emails"])},
            "reasons": reasons}


def report(session_dir: Path, *, max_ids: int | None = None) -> dict:
    """unreadable() for a session folder (mail.db opened read-only, the index attached when it is ready)."""
    conn = indexdb.open_mail(Path(session_dir))
    try:
        return unreadable(conn, max_ids=max_ids)
    finally:
        conn.close()


def summary(rep: dict) -> str:
    """One plain sentence per reason, for an answer or a tool result: "Not read in full: 175 attachments:
    scanned pages with no text layer (no OCR available) (pdf 175); ..."."""
    parts = []
    for r in rep.get("reasons", []):
        types = ", ".join(f"{k} {v}" for k, v in list(r["types"].items())[:4])
        parts.append(f"{r['attachments']} {r['label']} ({types})")
    if not parts:
        return f"Every one of the {rep.get('attachments', 0)} attachments was read."
    return (f"Of {rep.get('attachments', 0)} attachments, {rep.get('unread_attachments', 0)} were not read in full: "
            + "; ".join(parts) + ".")


__all__ = ["REASONS", "report", "summary", "unreadable"]

if __name__ == "__main__":      # python -m pstviewer.readability <session folder>: the counts, without ids
    import sys
    rep = report(Path(sys.argv[1]), max_ids=0)
    print(json.dumps(rep, indent=1))
