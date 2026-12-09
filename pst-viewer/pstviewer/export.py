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
import zipfile
from pathlib import Path
from typing import Callable

from . import emlbuild, search

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_CID_SRC = re.compile(r'src="cid:([^"]+)"', re.I)
_STORE_EXTS = {"jpg", "jpeg", "png", "gif", "zip", "rar", "7z", "gz", "docx", "xlsx", "pptx", "pdf", "mp3", "mp4", "heic", "webp"}

INLINE_IMAGE_MAX = 3 * 1024 * 1024
INLINE_TOTAL_MAX = 15 * 1024 * 1024


def safe_name(name: str, limit: int = 120) -> str:
    name = _BAD_CHARS.sub("_", name or "").strip(" .")
    if not name:
        name = "untitled"
    stem, dot, ext = name.rpartition(".")
    if dot and len(ext) <= 10:
        stem = stem[: max(1, limit - len(ext) - 1)]
        name = f"{stem}.{ext}"
    else:
        name = name[:limit]
    if name.split(".")[0].lower() in _RESERVED:
        name = "_" + name
    return name


def inline_images(db: sqlite3.Connection, blobs: Path, item_id: int, body: str, mode: str = "data",
                  rel_prefix: str = "") -> str:
    """Replace cid: image references with the real attachment.

    mode "data": embed small images as data: URIs (used in the viewer, which blocks all other loads).
    mode "relative": point at the copied attachment file (used in the web-page export)."""
    if "cid:" not in body.lower():
        return body
    rows = db.execute("SELECT id, position, filename, mime, blob, content_id, size FROM attachments "
                      "WHERE item_id=? AND content_id IS NOT NULL", (item_id,)).fetchall()
    by_cid = {(r["content_id"] or "").lower(): r for r in rows}
    total = [0]

    def repl(m):
        r = by_cid.get(m.group(1).strip("<>").lower())
        if r is None:
            return 'src=""'
        if mode == "relative":
            return f'src="{html.escape(rel_prefix + str(r["position"]) + "-" + safe_name(r["filename"]), quote=True)}"'
        mime = (r["mime"] or "").lower()
        if not mime.startswith("image/") or mime == "image/svg+xml":
            ext = (r["filename"].rsplit(".", 1)[-1] if "." in r["filename"] else "").lower()
            mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
                    "bmp": "image/bmp", "webp": "image/webp"}.get(ext, "")
        path = emlbuild.blob_path(blobs, r["blob"])
        if not mime or path is None or r["size"] > INLINE_IMAGE_MAX or total[0] + r["size"] > INLINE_TOTAL_MAX:
            return 'src=""'
        total[0] += r["size"]
        return f'src="data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"'

    return _CID_SRC.sub(repl, body)


def _item_ids(db: sqlite3.Connection, params: dict) -> list[int]:
    q = search.build(params)
    where, args = search._where(q)
    return [r[0] for r in db.execute(f"SELECT i.id FROM items i WHERE {where} ORDER BY i.folder_id, i.date DESC", args)]


def _fmt_date(iso: str | None) -> str:
    return iso.replace("T", " ").rstrip("Z")[:16] + " UTC" if iso else ""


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
        ids = _item_ids(self.db, self.params)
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
            w.writerow([folders.get(r["folder_id"], ""), r["item_type"], _fmt_date(r["date"]), r["sender_name"],
                        r["sender_email"], r["to_text"], r["cc_text"], r["subject"], "; ".join(atts),
                        ", ".join(json.loads(r["categories"])), ", ".join(json.loads(r["topics"])),
                        ", ".join(json.loads(r["tags"])), "yes" if not r["is_read"] else "",
                        "yes" if r["is_flagged"] else "", r["preview"]])
            self._tick(n, len(ids))
        z.writestr("items.csv", "﻿" + buf.getvalue())

    # ------------------------------------------------------------------ EML
    def _eml(self, z: zipfile.ZipFile, ids: list[int]):
        folders = {r[0]: r[1] for r in self.db.execute("SELECT id, path FROM folders")}
        used: set[str] = set()
        for n, iid in enumerate(ids, 1):
            r = self.db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
            fpath = "/".join(safe_name(p, 60) for p in (folders.get(r["folder_id"]) or "Mailbox").split("/"))
            stamp = (r["date"] or "").replace("T", " ").replace(":", "")[:15].rstrip("Z") or "no-date"
            base = safe_name(f"{stamp} {r['subject'] or '(no subject)'}", 100)
            if r["item_type"] == "appointment":
                data, ext = emlbuild.build_ics(r), "ics"
            elif r["item_type"] == "contact":
                data, ext = emlbuild.build_vcf(r), "vcf"
            else:
                try:
                    data, ext = emlbuild.build_eml(self.db, self.blobs, iid), "eml"
                except Exception as exc:
                    data, ext = f"This item could not be converted: {exc}".encode(), "txt"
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
        db = self.db
        folders = db.execute("SELECT * FROM folders ORDER BY position").fetchall()
        z.writestr("style.css", EXPORT_CSS)
        by_folder: dict[int, list] = {}
        all_ids = set(ids)
        # include attached emails of exported items, so their links work
        extra = [r[0] for r in db.execute(
            f"SELECT embedded_item_id FROM attachments WHERE embedded_item_id IS NOT NULL AND item_id IN "
            f"(SELECT value FROM json_each(?))", (json.dumps(ids),))]
        for e in extra:
            all_ids.add(e)
        total = len(all_ids)
        for n, iid in enumerate(sorted(all_ids), 1):
            r = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
            if r["parent_item_id"] is None:
                by_folder.setdefault(r["folder_id"], []).append(r)
            z.writestr(f"items/{iid}.html", self._item_page(r))
            for a in db.execute("SELECT * FROM attachments WHERE item_id=? ORDER BY position", (iid,)):
                path = emlbuild.blob_path(self.blobs, a["blob"])
                if path is not None:
                    comp = zipfile.ZIP_STORED if a["ext"] in _STORE_EXTS else zipfile.ZIP_DEFLATED
                    z.write(path, f"files/{iid}/{a['position']}-{safe_name(a['filename'])}", compress_type=comp)
            self._tick(n, total)
        # folder pages
        page_size = 500
        index_rows = []
        for f in folders:
            rows = sorted(by_folder.get(f["id"], []), key=lambda r: r["date"] or "", reverse=True)
            if not rows:
                continue
            pages = max(1, (len(rows) + page_size - 1) // page_size)
            for p in range(pages):
                chunk = rows[p * page_size:(p + 1) * page_size]
                z.writestr(f"folders/{f['id']}-{p + 1}.html", self._folder_page(f, chunk, p + 1, pages))
            index_rows.append(f'<tr><td style="padding-left:{8 + 14 * max(0, f["depth"] - 1)}px">'
                              f'<a href="folders/{f["id"]}-1.html">{html.escape(f["name"])}</a></td>'
                              f'<td class="num">{len(rows)}</td></tr>')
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
                when = _fmt_date(r["start_at"] or r["date"])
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
        if r["item_type"] in ("appointment", "meeting"):
            row("Starts", _fmt_date(r["start_at"]))
            row("Ends", _fmt_date(r["end_at"]))
            row("Where", r["location"])
            row("Repeats", r["recurrence"])
        details = json.loads(r["details"] or "{}")
        if r["item_type"] == "contact":
            for k, label in (("company", "Company"), ("job_title", "Job title"), ("department", "Department")):
                row(label, details.get(k))
            row("Email", ", ".join(details.get("emails", [])))
            for label, num in (details.get("phones") or {}).items():
                row(f"Phone ({label})", num)
            for label, addr in (details.get("addresses") or {}).items():
                row(f"Address ({label})", addr)
            row("Birthday", details.get("birthday"))
        if r["item_type"] == "task":
            row("Due", _fmt_date(details.get("due")))
            row("Status", details.get("status"))
        cats = json.loads(r["categories"] or "[]")
        row("Categories", ", ".join(cats))
        body = r["body_html"] or ""
        body = inline_images(db, self.blobs, r["id"], body, mode="relative", rel_prefix=f"../files/{r['id']}/")
        atts = []
        for a in db.execute("SELECT * FROM attachments WHERE item_id=? AND inline=0 ORDER BY position", (r["id"],)):
            if a["embedded_item_id"]:
                atts.append(f'<li>✉ <a href="{a["embedded_item_id"]}.html">{html.escape(a["filename"])}</a> (attached email)</li>')
            elif a["blob"]:
                atts.append(f'<li><a href="../files/{r["id"]}/{html.escape(str(a["position"]) + "-" + safe_name(a["filename"]), quote=True)}">'
                            f'{html.escape(a["filename"])}</a> <span class="muted">{_size(a["size"])}</span></li>')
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
