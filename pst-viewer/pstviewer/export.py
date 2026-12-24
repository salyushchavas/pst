"""Readable copies to download: web pages (.html), email files (.eml/.ics/.vcf) or a spreadsheet (.csv)."""

from __future__ import annotations

import base64
import csv
import html
import io
import json
import re
import sqlite3
import time
import unicodedata
import zipfile
import zlib
from datetime import timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from . import emlbuild, htmlsafe, indexdb, search
from .mapi import parse_iso

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]+')
_RESERVED_BASE = {"con", "prn", "aux", "nul", "conin$", "conout$"}
_RESERVED_NUM = re.compile(r"^(com|lpt)[0-9\u00b9\u00b2\u00b3]$")
_CID_SRC = re.compile(r'src="cid:([^"]+)"', re.I)
_STORE_EXTS = {"jpg", "jpeg", "png", "gif", "zip", "rar", "7z", "gz", "docx", "xlsx", "pptx", "pdf", "mp3", "mp4", "heic", "webp"}
# Pictures shown inside an email: only these types, never anything a browser would run.
_SAFE_IMAGE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/bmp", "image/webp"}
_MIME_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/x-ms-bmp": "image/bmp",
                 "image/x-png": "image/png"}
_IMAGE_BY_EXT = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "jpe": "image/jpeg",
                 "gif": "image/gif", "bmp": "image/bmp", "webp": "image/webp"}
_CSV_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# a signed number and nothing else: never run as a formula (csv_cell)
_PLAIN_NUMBER = re.compile(r"[+-](?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?")

INLINE_IMAGE_MAX = 3 * 1024 * 1024
INLINE_TOTAL_MAX = 15 * 1024 * 1024
MAX_NAME_BYTES = 240      # file names in downloads and zips (most file systems allow 255 bytes)
MAX_EML_PATH = 150        # characters of a relative path inside the .eml zip (Windows: 260 in all)
MAX_EML_FOLDER = 90       # characters of the folder part of that path


def _is_reserved(name: str) -> bool:
    """Windows device names (CON, COM1, LPT\u00b9 ...), with or without an extension; Windows ignores
    trailing spaces and dots, so "con .txt" counts too."""
    base = name.split(".", 1)[0].rstrip(" .").lower()
    return base in _RESERVED_BASE or bool(_RESERVED_NUM.match(base))


def _cut_bytes(s: str, n: int) -> str:
    data = s.encode("utf-8")
    if len(data) <= n:
        return s
    return data[:n].decode("utf-8", "ignore")


def safe_name(name: str, limit: int = 120) -> str:
    """A file name that is safe on Windows, macOS and Linux and inside a zip.

    Removes path characters, control characters and invisible format characters (such as the
    right-to-left override U+202E that can disguise "invoice\u202efdp.exe" as "invoiceexe.pdf"),
    avoids Windows device names and keeps the name under `limit` characters and MAX_NAME_BYTES bytes."""
    name = "".join(ch for ch in (name or "") if unicodedata.category(ch) not in ("Cf", "Cc", "Cs", "Co"))
    name = _BAD_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "untitled"
    stem, dot, ext = name.rpartition(".")
    if dot and stem and 0 < len(ext) <= 10 and " " not in ext:
        room = max(1, limit - len(ext) - 1)
        stem = _cut_bytes(stem[:room], max(1, MAX_NAME_BYTES - len(ext.encode("utf-8")) - 1)).rstrip(" .") or "_"
        name = f"{stem}.{ext}"
    else:
        name = _cut_bytes(name[:limit], MAX_NAME_BYTES).rstrip(" .") or "untitled"
    if _is_reserved(name):
        name = "_" + name
    return name


def att_file_name(a) -> str:
    """The name an attachment gets inside an export zip (position keeps same-named files apart)."""
    return safe_name(f"{a['position']}-{a['filename'] or 'attachment'}")


def _url(path: str) -> str:
    """A relative link to a file in the export: each part percent-encoded ("#", "%", "?" ...)."""
    return "/".join(quote(part, safe="") if part not in ("..", ".") else part for part in path.split("/"))


def _image_mime(mime: str | None, filename: str) -> str:
    m = (mime or "").lower().split(";")[0].strip()
    m = _MIME_ALIASES.get(m, m)
    if m in _SAFE_IMAGE_MIMES:
        return m
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _IMAGE_BY_EXT.get(ext, "")


def body_html(r) -> str:
    """An item's HTML as it is shown: its original HTML made safe again now, so a mailbox opened before the
    sanitiser learned something (a button's "background:" colour, a link around a picture that is not loaded)
    shows it too; else the safe copy made when the mailbox was opened."""
    try:
        if r["body_kind"] in ("html", "rtf-html") and r["raw_html"]:
            return htmlsafe.sanitize(zlib.decompress(r["raw_html"]).decode("utf-8", "replace"))[0]
    except (IndexError, KeyError, zlib.error, ValueError):
        pass
    return r["body_html"] or ""


def inline_images(db: sqlite3.Connection, blobs: Path, item_id: int, body: str, mode: str = "data",
                  rel_prefix: str = "") -> str:
    """Replace cid: image references with the real attachment.

    mode "data": embed small images as data: URIs (used in the viewer, which blocks all other loads).
    mode "relative": point at the copied attachment file (used in the web-page export).
    This runs after the HTML sanitiser, so every value written here is escaped and only plain
    picture types are used."""
    if "cid:" not in body.lower():
        return body
    rows = db.execute("SELECT id, position, filename, mime, blob, content_id, size FROM attachments "
                      "WHERE item_id=? AND content_id IS NOT NULL", (item_id,)).fetchall()
    by_cid = {(r["content_id"] or "").lower(): r for r in rows}
    total = [0]

    def repl(m):
        r = by_cid.get(html.unescape(m.group(1)).strip("<>").lower())
        if r is None:
            return 'src=""'
        if mode == "relative":
            if not r["blob"]:
                return 'src=""'
            return f'src="{html.escape(rel_prefix + _url(att_file_name(r)), quote=True)}"'
        mime = _image_mime(r["mime"], r["filename"] or "")
        path = emlbuild.blob_path(blobs, r["blob"])
        if not mime or path is None or r["size"] > INLINE_IMAGE_MAX or total[0] + r["size"] > INLINE_TOTAL_MAX:
            return 'src=""'
        total[0] += r["size"]
        src = f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"
        return f'src="{html.escape(src, quote=True)}"'

    return _CID_SRC.sub(repl, body)


def csv_cell(value) -> str:
    """A spreadsheet cell that is never run as a formula (CSV injection): text starting with
    = + - @ tab or carriage return gets a leading apostrophe. A plain signed number ("-5", "+1,250.50", "-0.75",
    "-1.2E+3") is no formula and stays as written, so a spreadsheet still reads it as a number."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    s = "" if value is None else str(value)
    if s.startswith(_CSV_FORMULA_START) and not _PLAIN_NUMBER.fullmatch(s):
        return "'" + s
    return s


def _item_ids(db: sqlite3.Connection, params: dict, *, has_index: bool = False) -> list[int]:
    q = search.build(params, has_index=has_index, db=db)
    where, args = search._where(q)
    search.day_function(db)         # the user's days, as the list read them
    return [r[0] for r in db.execute(f"SELECT i.id FROM items i WHERE {where} ORDER BY i.folder_id, i.date DESC", args)]


def _fmt_date(iso: str | None) -> str:
    return iso.replace("T", " ").rstrip("Z")[:16] + " UTC" if iso else ""


def _fmt_day(iso: str | None) -> str:
    """A date-only value (UTC midnight of the day): the day, without a time."""
    return iso[:10] if iso else ""


_ONE_DAY = timedelta(days=1)


def _when(r, iso: str | None) -> str:
    return _fmt_day(iso) if r["all_day"] else _fmt_date(iso)


def _size(n: int | None) -> str:
    n = n or 0
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


class Exporter:
    def __init__(self, work_dir: Path, out_path: Path, params: dict, fmt: str,
                 progress: Callable[[dict], None] | None = None, title: str = "Mailbox"):
        self.work_dir = Path(work_dir)
        self.blobs = self.work_dir / "blobs"
        self.out_path = Path(out_path)
        self.params = params or {}
        self.fmt = fmt
        self.title = title
        self.progress = progress or (lambda p: None)
        self._last = 0.0

    def _tick(self, done, total):
        now = time.monotonic()
        if now - self._last > 0.5 or done == total:
            self._last = now
            self.progress({"done": done, "total": total})

    def run(self) -> dict:
        self.db = sqlite3.connect(f"file:{self.work_dir / 'mail.db'}?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row
        attached = indexdb.attach(self.db, self.work_dir)
        ids = _item_ids(self.db, self.params, has_index=attached)
        tmp = self.out_path.with_suffix(".part")
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=6) as z:
            if self.fmt == "csv":
                self._csv(z, ids)
            elif self.fmt == "eml":
                self._eml(z, ids)
            else:
                self._html(z, ids)
        tmp.replace(self.out_path)
        self.db.close()
        return {"items": len(ids), "size": self.out_path.stat().st_size}

    # ------------------------------------------------------------------ CSV
    def _csv(self, z: zipfile.ZipFile, ids: list[int]):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Folder", "Type", "Date (UTC)", "From name", "From email", "To", "Cc", "Subject",
                    "Attachments", "Categories", "Suggested topics", "Labels", "Unread", "Flagged", "Preview"])
        folders = {r[0]: r[1] for r in self.db.execute("SELECT id, path FROM folders")}
        for n, iid in enumerate(ids, 1):
            r = self.db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
            atts = [a[0] for a in self.db.execute("SELECT filename FROM attachments WHERE item_id=? AND inline=0", (iid,))]
            date = _fmt_day(r["date"]) if r["all_day"] else _fmt_date(r["date"])
            w.writerow([csv_cell(v) for v in (
                folders.get(r["folder_id"], ""), r["item_type"], date, r["sender_name"],
                r["sender_email"], r["to_text"], r["cc_text"], r["subject"], "; ".join(atts),
                ", ".join(json.loads(r["categories"])), ", ".join(json.loads(r["topics"])),
                ", ".join(json.loads(r["tags"])), "yes" if not r["is_read"] else "",
                "yes" if r["is_flagged"] else "", r["preview"])])
            self._tick(n, len(ids))
        z.writestr("items.csv", "﻿" + buf.getvalue())

    # ------------------------------------------------------------------ EML
    def _folder_dirs(self) -> dict[int, str]:
        """A short, unique folder path for every folder, so no path in the zip gets too long for
        Windows ("Extract All" fails past 260 characters)."""
        out: dict[int, str] = {}
        used: set[str] = set()
        for r in self.db.execute("SELECT id, path, name FROM folders ORDER BY position"):
            parts = [safe_name(p, 40) for p in (r["path"] or "Mailbox").split("/") if p] or ["Mailbox"]
            d = "/".join(parts)
            if len(d) > MAX_EML_FOLDER:
                # keep the top folder and the folder itself; the levels between are left out
                d = f"{parts[0][:30]}/{parts[-1][:40]}" if len(parts) > 1 else parts[0][:60]
            base, k = d, 2
            while d.lower() in used:
                d = f"{base} ({k})"
                k += 1
            used.add(d.lower())
            out[r["id"]] = d
        return out

    def _eml(self, z: zipfile.ZipFile, ids: list[int]):
        dirs = self._folder_dirs()
        used: set[str] = set()
        for n, iid in enumerate(ids, 1):
            r = self.db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
            fpath = dirs.get(r["folder_id"]) or "Mailbox"
            stamp = (r["date"] or "").replace("T", " ").replace(":", "")[:15].rstrip("Z") or "no-date"
            if r["item_type"] == "appointment":
                data, ext = emlbuild.build_ics(r), "ics"
            elif r["item_type"] == "contact":
                data, ext = emlbuild.build_vcf(r), "vcf"
            else:
                try:
                    data, ext = emlbuild.build_eml(self.db, self.blobs, iid), "eml"
                except Exception as exc:
                    data, ext = f"This item could not be converted: {exc}".encode(), "txt"
            room = max(20, MAX_EML_PATH - len(fpath) - len(ext) - 2 - 5)  # "/", ".", " (99)"
            base = safe_name(f"{stamp} {r['subject'] or '(no subject)'}", min(100, room))
            name = f"{fpath}/{base}.{ext}"
            k = 2
            while name.lower() in used:
                name = f"{fpath}/{base} ({k}).{ext}"
                k += 1
            used.add(name.lower())
            z.writestr(name, data)
            self._tick(n, len(ids))
        z.writestr("README.txt", README_EML)

    # ------------------------------------------------------------------ HTML
    def _html(self, z: zipfile.ZipFile, ids: list[int]):
        """Web pages. Memory stays about the same for any mailbox size: one item is read at a time
        and the folder pages are built from the database at the end, not from a list in memory."""
        db = self.db
        z.writestr("style.css", EXPORT_CSS)
        db.execute("CREATE TEMP TABLE IF NOT EXISTS export_ids(id INTEGER PRIMARY KEY)")
        db.execute("DELETE FROM temp.export_ids")
        db.executemany("INSERT OR IGNORE INTO temp.export_ids(id) VALUES(?)", ((i,) for i in ids))
        # include attached emails of exported items, and theirs in turn, so every link works
        while True:
            cur = db.execute("""INSERT OR IGNORE INTO temp.export_ids(id)
                                SELECT a.embedded_item_id FROM attachments a JOIN temp.export_ids e ON e.id = a.item_id
                                WHERE a.embedded_item_id IS NOT NULL
                                AND a.embedded_item_id NOT IN (SELECT id FROM temp.export_ids)""")
            if cur.rowcount <= 0:
                break
        total = db.execute("SELECT COUNT(*) FROM temp.export_ids").fetchone()[0]
        last = 0
        n = 0
        while True:
            batch = [x[0] for x in db.execute("SELECT id FROM temp.export_ids WHERE id > ? ORDER BY id LIMIT 500", (last,))]
            if not batch:
                break
            last = batch[-1]
            for iid in batch:
                n += 1
                r = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
                if r is None:
                    continue
                z.writestr(f"items/{iid}.html", self._item_page(r))
                for a in db.execute("SELECT position, filename, blob, ext FROM attachments WHERE item_id=? ORDER BY position", (iid,)):
                    path = emlbuild.blob_path(self.blobs, a["blob"])
                    if path is not None:
                        comp = zipfile.ZIP_STORED if a["ext"] in _STORE_EXTS else zipfile.ZIP_DEFLATED
                        z.write(path, f"files/{iid}/{att_file_name(a)}", compress_type=comp)
                self._tick(n, total)
        # folder pages
        page_size = 500
        index_rows = []
        cols = "i.id, i.item_type, i.all_day, i.date, i.start_at, i.sender_name, i.sender_email, i.subject, i.att_count"
        for f in db.execute("SELECT * FROM folders ORDER BY position").fetchall():
            where = "FROM items i JOIN temp.export_ids e ON e.id = i.id WHERE i.folder_id = ? AND i.parent_item_id IS NULL"
            count = db.execute(f"SELECT COUNT(*) {where}", (f["id"],)).fetchone()[0]
            if not count:
                continue
            pages = max(1, (count + page_size - 1) // page_size)
            cur = db.execute(f"SELECT {cols} {where} ORDER BY COALESCE(i.date, '') DESC, i.id", (f["id"],))
            for p in range(pages):
                chunk = cur.fetchmany(page_size)
                z.writestr(f"folders/{f['id']}-{p + 1}.html", self._folder_page(f, chunk, p + 1, pages))
            index_rows.append(f'<tr><td style="padding-left:{8 + 14 * max(0, f["depth"] - 1)}px">'
                              f'<a href="folders/{f["id"]}-1.html">{html.escape(f["name"])}</a></td>'
                              f'<td class="num">{count}</td></tr>')
        stats = json.loads((db.execute("SELECT value FROM meta WHERE key='stats'").fetchone() or ["{}"])[0])
        z.writestr("index.html", _page(self.title, f"""
            <h1>{html.escape(self.title)}</h1>
            <p class="muted">Readable copy made by PST Viewer. Open any folder to see its emails.
            Everything works offline: no internet needed.</p>
            <p class="muted">{stats.get('items', len(ids))} items · exported {time.strftime('%Y-%m-%d %H:%M')}</p>
            <table class="list"><thead><tr><th>Folder</th><th class="num">Items</th></tr></thead>
            <tbody>{''.join(index_rows)}</tbody></table>""", css="style.css"))
        z.writestr("README.txt", README_HTML)

    def _folder_page(self, f, rows, page: int, pages: int) -> str:
        trs = []
        for r in rows:
            who = r["sender_name"] or r["sender_email"]
            if r["item_type"] in ("appointment", "meeting"):
                when = _when(r, r["start_at"] or r["date"])
            else:
                when = _fmt_date(r["date"])
            clip = " 📎" if r["att_count"] else ""
            trs.append(f'<tr><td class="date">{html.escape(when)}</td><td>{html.escape(who)}</td>'
                       f'<td><a href="../items/{r["id"]}.html">{html.escape(r["subject"] or "(no subject)")}</a>{clip}</td></tr>')
        nav = ""
        if pages > 1:
            links = [f'<a href="{f["id"]}-{p}.html">{p}</a>' if p != page else f"<b>{p}</b>" for p in range(1, pages + 1)]
            nav = f'<p class="pager">Page: {" ".join(links)}</p>'
        return _page(f["name"], f"""
            <p><a href="../index.html">← All folders</a></p>
            <h1>{html.escape(f['path'] or f['name'])}</h1>
            <input id="filter" type="search" placeholder="Filter this page…" aria-label="Filter this page">
            {nav}
            <table class="list" id="rows"><thead><tr><th>Date</th><th>From</th><th>Subject</th></tr></thead>
            <tbody>{''.join(trs)}</tbody></table>{nav}
            <script>
            document.getElementById('filter').addEventListener('input', function (e) {{
              var q = e.target.value.toLowerCase();
              document.querySelectorAll('#rows tbody tr').forEach(function (tr) {{
                tr.style.display = tr.textContent.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
              }});
            }});
            </script>""", css="../style.css")

    def _item_page(self, r) -> str:
        db = self.db
        rows = []

        def row(label, value):
            if value:
                rows.append(f"<tr><th>{html.escape(label)}</th><td>{html.escape(str(value))}</td></tr>")

        row("From", f"{r['sender_name']} <{r['sender_email']}>" if r["sender_email"] and r["sender_name"] != r["sender_email"] else (r["sender_name"] or r["sender_email"]))
        row("To", r["to_text"])
        row("Cc", r["cc_text"])
        row("Bcc", r["bcc_text"])
        row("Sent", _fmt_date(r["sent_at"]))
        row("Received", _fmt_date(r["received_at"]))
        details = json.loads(r["details"] or "{}")
        if r["item_type"] in ("appointment", "meeting"):
            if r["all_day"]:
                start, end = parse_iso(r["start_at"]), parse_iso(r["end_at"])
                last = _fmt_day((end - _ONE_DAY).strftime("%Y-%m-%dT%H:%M:%SZ")) if start and end and end - _ONE_DAY > start else ""
                row("When", f"{_fmt_day(r['start_at'])}{' to ' + last if last else ''} (all day)" if r["start_at"] else "")
            else:
                row("Starts", _fmt_date(r["start_at"]))
                row("Ends", _fmt_date(r["end_at"]))
            row("Where", r["location"])
            row("Repeats", r["recurrence"])
            row("Time zone", details.get("time_zone"))
            for line in details.get("changed_occurrences") or []:
                row("Changed occurrence", line)
        if r["item_type"] == "contact":
            for k, label in (("company", "Company"), ("job_title", "Job title"), ("department", "Department")):
                row(label, details.get(k))
            row("Email", ", ".join(details.get("emails", [])))
            for label, num in (details.get("phones") or {}).items():
                row(f"Phone ({label})", num)
            for label, addr in (details.get("addresses") or {}).items():
                row(f"Address ({label})", addr)
            row("Birthday", _fmt_day(details.get("birthday")))
        if r["item_type"] == "task":
            row("Start date", _fmt_day(details.get("start")))
            row("Due", _fmt_day(details.get("due")))
            row("Status", details.get("status"))
            if details.get("percent") is not None:
                row("% complete", f"{details['percent']}%")
            row("Owner", details.get("owner"))
            row("Repeats", r["recurrence"])
        if r["item_type"] == "distlist":
            for m in db.execute("SELECT name, email FROM recipients WHERE item_id=? AND kind='member'", (r["id"],)):
                row("Member", f"{m['name']} <{m['email']}>" if m["email"] and m["name"] != m["email"] else (m["name"] or m["email"]))
        row("Note", details.get("note"))
        cats = json.loads(r["categories"] or "[]")
        row("Categories", ", ".join(cats))
        body = body_html(r)
        body = inline_images(db, self.blobs, r["id"], body, mode="relative", rel_prefix=f"../files/{r['id']}/")
        atts = []
        for a in db.execute("SELECT * FROM attachments WHERE item_id=? AND inline=0 ORDER BY position", (r["id"],)):
            if a["embedded_item_id"]:
                atts.append(f'<li>✉ <a href="{a["embedded_item_id"]}.html">{html.escape(a["filename"])}</a> (attached email)</li>')
            elif a["blob"]:
                href = html.escape(f"../files/{r['id']}/" + _url(att_file_name(a)), quote=True)
                atts.append(f'<li><a href="{href}">{html.escape(a["filename"])}</a> <span class="muted">{_size(a["size"])}</span></li>')
            else:
                atts.append(f'<li>{html.escape(a["filename"])} <span class="muted">{html.escape(a["note"] or "")}</span></li>')
        crypto_note = ""
        if r["crypto"] in ("smime", "legacy-secure", "irm", "pgp"):
            crypto_note = f'<p class="notice">{html.escape(CRYPTO_NOTES[r["crypto"]])}</p>'
        back = f'<a href="../folders/{r["folder_id"]}-1.html">← Back to folder</a>' if r["parent_item_id"] is None \
            else f'<a href="{r["parent_item_id"]}.html">← Back to the email this was attached to</a>'
        return _page(r["subject"] or "(no subject)", f"""
            <p>{back}</p>
            <h1>{html.escape(r['subject'] or '(no subject)')}</h1>
            <table class="headers">{''.join(rows)}</table>
            {crypto_note}
            {('<h2>Attachments</h2><ul class="atts">' + ''.join(atts) + '</ul>') if atts else ''}
            <div class="body">{body}</div>""", css="../style.css")


CRYPTO_NOTES = {
    "smime": "This email is encrypted with S/MIME. Its content can only be read with the recipient's personal "
             "certificate (private key). Ask IT if the key is still available.",
    "legacy-secure": "This email was protected with an old Outlook security feature. Its content cannot be shown here.",
    "irm": "This email is protected by Microsoft rights management (\"Do not forward\" / Purview encryption). "
           "Only Microsoft 365 or the original rights server can open it.",
    "pgp": "This email is encrypted with PGP. It can only be read with the recipient's PGP key.",
}


def _page(title: str, body: str, css: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{html.escape(title)}</title><link rel="stylesheet" href="{css}"></head>'
            f'<body><main>{body}</main></body></html>')


EXPORT_CSS = """
body{font:15px/1.5 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#1d2433;background:#f6f7f9;margin:0}
main{max-width:1000px;margin:0 auto;padding:24px;background:#fff;min-height:100vh}
h1{font-size:22px;margin:8px 0 12px}h2{font-size:16px;margin:20px 0 8px}
a{color:#0b5cad}.muted{color:#667085}.num{text-align:right}.date{white-space:nowrap;color:#475467}
table.list{border-collapse:collapse;width:100%}table.list th,table.list td{border-bottom:1px solid #e4e7ec;padding:6px 8px;text-align:left;vertical-align:top}
table.list th{background:#f2f4f7;font-weight:600}
table.headers th{text-align:left;color:#475467;font-weight:600;padding:2px 12px 2px 0;vertical-align:top;white-space:nowrap}
table.headers td{padding:2px 0}
.body{border-top:1px solid #e4e7ec;margin-top:16px;padding-top:16px;overflow-x:auto}
.pstv-plain{white-space:pre-wrap;font-family:inherit}
.notice{background:#fff7e6;border:1px solid #f5c26b;padding:10px 12px;border-radius:6px}
#filter{width:100%;max-width:360px;padding:8px 10px;margin:4px 0 12px;border:1px solid #d0d5dd;border-radius:6px;font:inherit}
.pager b{padding:0 4px}.pager a{padding:0 4px}
"""

README_HTML = """PST Viewer - readable copy
=========================

Open "index.html" in any web browser (double-click it). No internet or Outlook is needed.

- index.html      list of folders
- folders/        one page per folder (500 emails per page) with a filter box
- items/          one page per email, calendar entry or contact
- files/          the attachments

Pictures from the internet inside emails were removed for privacy and safety.
"""

README_EML = """PST Viewer - email files
========================

Each email is a standard .eml file in a folder that matches the original mailbox.
Double-click to open in Outlook, Windows Mail, Apple Mail or Thunderbird.
Calendar entries are .ics files and contacts are .vcf files.
"""
