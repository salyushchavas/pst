"""Rebuild standard files from the extracted data: .eml (email), .ics (calendar), .vcf (contact)."""

from __future__ import annotations

import json
import mimetypes
import re
import sqlite3
import zlib
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
from pathlib import Path

_CTRL = re.compile(r"[\r\n\t\x00-\x1f]+")


def _h(value: str) -> str:
    """Header-safe value (no line breaks or control characters)."""
    return _CTRL.sub(" ", value or "").strip()


def _dt(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=__import__("datetime").timezone.utc)
    except ValueError:
        return None


def blob_path(blobs: Path, digest: str | None) -> Path | None:
    if not digest or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    p = blobs / digest[:2] / digest
    return p if p.exists() else None


def _addr(name: str, email: str) -> str:
    name, email = _h(name), _h(email)
    if email and "@" in email:
        return formataddr((name if name and name.lower() != email.lower() else "", email))
    return name or email


def build_eml(db: sqlite3.Connection, blobs: Path, item_id: int) -> bytes:
    """One item as a standard .eml file; attached emails are nested inside it as real messages."""
    return _build_message(db, blobs, item_id, 0).as_bytes(policy=policy.SMTP)


def _build_message(db: sqlite3.Connection, blobs: Path, item_id: int, depth: int) -> EmailMessage:
    it = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if it is None:
        raise KeyError(item_id)
    msg = EmailMessage(policy=policy.SMTP)
    sender = _addr(it["sender_name"], it["sender_email"])
    if sender:
        msg["From"] = sender
    recips = db.execute("SELECT kind, name, email FROM recipients WHERE item_id=?", (item_id,)).fetchall()
    for kind, header in (("to", "To"), ("cc", "Cc"), ("bcc", "Bcc")):
        vals = [_addr(r["name"], r["email"]) for r in recips if r["kind"] == kind]
        vals = [v for v in vals if v]
        if vals:
            msg[header] = ", ".join(vals)
    msg["Subject"] = _h(it["subject"])
    dt = _dt(it["sent_at"]) or _dt(it["received_at"]) or _dt(it["date"])
    if dt:
        msg["Date"] = format_datetime(dt)
    mid = _h(it["message_id"] or "")
    msg["Message-ID"] = mid if mid.startswith("<") else (f"<{mid}>" if mid else make_msgid(domain="pst-viewer.local"))
    if it["in_reply_to"]:
        msg["In-Reply-To"] = _h(it["in_reply_to"])
    if it["importance"] == 2:
        msg["Importance"] = "high"
    cats = json.loads(it["categories"] or "[]")
    if cats:
        msg["Keywords"] = _h(", ".join(cats))

    text = it["body_text"] or ""
    extra = _calendar_text(it)
    if extra:
        text = extra + "\n\n" + text
    msg.set_content(text or " ", charset="utf-8")
    html = zlib.decompress(it["raw_html"]).decode("utf-8", "replace") if it["raw_html"] else None
    if html:
        msg.add_alternative(html, subtype="html", charset="utf-8")

    for a in db.execute("SELECT * FROM attachments WHERE item_id=? ORDER BY position", (item_id,)):
        if a["embedded_item_id"] and depth < 5:
            try:
                inner = _build_message(db, blobs, a["embedded_item_id"], depth + 1)
            except KeyError:
                continue
            stem = re.sub(r"\.(msg|eml)$", "", _h(a["filename"]), flags=re.I) or "attached email"
            # a message/rfc822 part must not be base64-encoded (RFC 2046), so attach the message itself
            msg.add_attachment(inner, filename=stem[:150] + ".eml")
            continue
        path = blob_path(blobs, a["blob"])
        if path is None:
            continue
        ctype = a["mime"] if a["mime"] and "/" in a["mime"] else (mimetypes.guess_type(a["filename"])[0] or "application/octet-stream")
        maintype, subtype = ctype.split("/", 1)
        kwargs = {"filename": _h(a["filename"]) or "attachment"}
        if a["inline"] and a["content_id"]:
            kwargs["cid"] = f"<{_h(a['content_id'])}>"
            kwargs["disposition"] = "inline"
        # always as bytes (base64): re-encoding text files would damage ones that are not UTF-8
        msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, **kwargs)
    return msg


def _calendar_text(it) -> str:
    if it["item_type"] not in ("appointment", "meeting"):
        return ""
    lines = []
    if it["start_at"]:
        lines.append(f"When: {it['start_at'].replace('T', ' ').rstrip('Z')} UTC"
                     + (f" to {it['end_at'].replace('T', ' ').rstrip('Z')} UTC" if it["end_at"] else ""))
    if it["location"]:
        lines.append(f"Where: {it['location']}")
    if it["recurrence"]:
        lines.append(f"Repeats: {it['recurrence']}")
    return "\n".join(lines)


def _ics_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def build_ics(it) -> bytes:
    def ics_time(iso):
        return iso.replace("-", "").replace(":", "") if iso else None
    start, end = ics_time(it["start_at"]), ics_time(it["end_at"])
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//PST Viewer//EN", "BEGIN:VEVENT",
             f"UID:pstviewer-{it['id']}@pst-viewer.local"]
    if it["all_day"] and start:
        lines.append(f"DTSTART;VALUE=DATE:{start[:8]}")
        if end:
            lines.append(f"DTEND;VALUE=DATE:{end[:8]}")
    else:
        if start:
            lines.append(f"DTSTART:{start}")
        if end:
            lines.append(f"DTEND:{end}")
    lines.append(f"SUMMARY:{_ics_escape(it['subject'])}")
    if it["location"]:
        lines.append(f"LOCATION:{_ics_escape(it['location'])}")
    desc = "\n".join(x for x in (f"Repeats: {it['recurrence']}" if it["recurrence"] else "", it["body_text"] or "") if x)
    if desc:
        lines.append(f"DESCRIPTION:{_ics_escape(desc[:20000])}")
    if it["sender_email"]:
        lines.append(f"ORGANIZER;CN={_ics_escape(it['sender_name'])}:mailto:{it['sender_email']}")
    lines += ["END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(lines).encode("utf-8")


def _vcf_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def build_vcf(it) -> bytes:
    d = json.loads(it["details"] or "{}")
    name = d.get("name") or it["subject"] or "Contact"
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{_vcf_escape(name)}",
             f"N:{_vcf_escape(d.get('last_name', ''))};{_vcf_escape(d.get('first_name', ''))};;;"]
    if d.get("company") or d.get("department"):
        lines.append(f"ORG:{_vcf_escape(d.get('company', ''))};{_vcf_escape(d.get('department', ''))}")
    if d.get("job_title"):
        lines.append(f"TITLE:{_vcf_escape(d['job_title'])}")
    for e in d.get("emails", []):
        lines.append(f"EMAIL;TYPE=INTERNET:{_vcf_escape(e)}")
    phone_types = {"Business": "WORK,VOICE", "Business 2": "WORK,VOICE", "Mobile": "CELL", "Home": "HOME,VOICE",
                   "Business fax": "WORK,FAX", "Pager": "PAGER"}
    for label, num in (d.get("phones") or {}).items():
        lines.append(f"TEL;TYPE={phone_types.get(label, 'VOICE')}:{_vcf_escape(num)}")
    for label, addr in (d.get("addresses") or {}).items():
        lines.append(f"ADR;TYPE={'WORK' if label == 'Work' else 'HOME' if label == 'Home' else 'OTHER'}:;;{_vcf_escape(addr)};;;;")
    if d.get("birthday"):
        lines.append(f"BDAY:{d['birthday']}")
    if d.get("web_page"):
        lines.append(f"URL:{_vcf_escape(d['web_page'])}")
    if it["body_text"]:
        lines.append(f"NOTE:{_vcf_escape(it['body_text'][:5000])}")
    lines += ["END:VCARD", ""]
    return "\r\n".join(lines).encode("utf-8")
