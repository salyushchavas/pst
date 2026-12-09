"""Rebuild standard files from the extracted data: .eml (email), .ics (calendar), .vcf (contact)."""

from __future__ import annotations

import json
import mimetypes
import re
import sqlite3
import zlib
from datetime import datetime, timedelta, timezone
from email import policy
from email.headerregistry import Address, Group
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path

from .mapi import TimeZone, _transition, fmt_day, parse_iso

_CTRL = re.compile(r"[\r\n\t\x00-\x1f\x7f]+")
_TEXT_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # control characters other than TAB and LF
_EMAIL = re.compile(r"^[^\s@<>\"(),;:\\\[\]]+@[^\s@<>\"(),;:\\\[\]]+\.[^\s@<>\"(),;:\\\[\]]+$")


def _h(value: str) -> str:
    """Header-safe value (no line breaks or control characters)."""
    return _CTRL.sub(" ", value or "").strip()


def _dt(iso: str | None) -> datetime | None:
    d = parse_iso(iso)
    return d.replace(tzinfo=timezone.utc) if d else None


def blob_path(blobs: Path, digest: str | None) -> Path | None:
    if not digest or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    p = blobs / digest[:2] / digest
    return p if p.exists() else None


def _address(name: str, email: str):
    """A header address. People without a usable email address become an empty RFC 5322 group
    ("Name":;) so no mail program mistakes their name for an address."""
    name, email = _h(name), _h(email)
    if email and _EMAIL.match(email) and email.isascii():
        local, domain = email.rsplit("@", 1)
        try:
            return Address(display_name=name if name and name.lower() != email.lower() else "",
                           username=local, domain=domain)
        except (ValueError, TypeError):
            pass
    label = name or email
    if label and email and email.lower() not in label.lower():
        label = f"{label} ({email})"
    return Group(display_name=label, addresses=()) if label else None


def _set_addresses(msg: EmailMessage, header: str, people: list) -> None:
    vals = [a for a in (_address(n, e) for n, e in people) if a is not None]
    if not vals:
        return
    try:
        msg[header] = vals
    except Exception:
        msg[header] = ", ".join(_h(n or e) for n, e in people if (n or e))


def full_text(it) -> str:
    """The item's whole plain text (body_text is shortened for the search index)."""
    try:
        if it["body_full"]:
            return zlib.decompress(it["body_full"]).decode("utf-8", "replace")
    except (IndexError, KeyError, zlib.error):
        pass
    return it["body_text"] or ""


def build_eml(db: sqlite3.Connection, blobs: Path, item_id: int) -> bytes:
    """One item as a standard .eml file; attached emails are nested inside it as real messages."""
    return _build_message(db, blobs, item_id, 0).as_bytes(policy=policy.SMTP)


def _build_message(db: sqlite3.Connection, blobs: Path, item_id: int, depth: int) -> EmailMessage:
    it = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if it is None:
        raise KeyError(item_id)
    msg = EmailMessage(policy=policy.SMTP)
    if it["sender_name"] or it["sender_email"]:
        _set_addresses(msg, "From", [(it["sender_name"], it["sender_email"])])
    recips = db.execute("SELECT kind, name, email FROM recipients WHERE item_id=?", (item_id,)).fetchall()
    for kind, header in (("to", "To"), ("cc", "Cc"), ("bcc", "Bcc")):
        _set_addresses(msg, header, [(r["name"], r["email"]) for r in recips if r["kind"] == kind])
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

    text = full_text(it)
    extra = _calendar_text(it) or _task_text(it) or _list_text(it, recips)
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
        ctype = a["mime"] if a["mime"] and re.fullmatch(r"[\w.+-]+/[\w.+-]+", a["mime"]) else \
            (mimetypes.guess_type(a["filename"])[0] or "application/octet-stream")
        maintype, subtype = ctype.split("/", 1)
        kwargs = {"filename": _h(a["filename"]) or "attachment"}
        if a["inline"] and a["content_id"]:
            kwargs["cid"] = f"<{_h(a['content_id'])}>"
            kwargs["disposition"] = "inline"
        # always as bytes (base64): re-encoding text files would damage ones that are not UTF-8
        msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, **kwargs)
    return msg


def _day(iso: str | None) -> str:
    d = parse_iso(iso)
    return fmt_day(d) if d else ""


def _when(it) -> str:
    if not it["start_at"]:
        return ""
    if it["all_day"]:
        # date-only values: UTC midnight of the day; the end is exclusive
        start, end = parse_iso(it["start_at"]), parse_iso(it["end_at"])
        last = end - timedelta(days=1) if end and start and end - timedelta(days=1) > start else None
        return f"{fmt_day(start)}" + (f" to {fmt_day(last)}" if last else "") + " (all day)"
    return (f"{it['start_at'].replace('T', ' ').rstrip('Z')} UTC"
            + (f" to {it['end_at'].replace('T', ' ').rstrip('Z')} UTC" if it["end_at"] else ""))


def _calendar_text(it) -> str:
    if it["item_type"] not in ("appointment", "meeting"):
        return ""
    lines = []
    if it["start_at"]:
        lines.append(f"When: {_when(it)}")
    if it["location"]:
        lines.append(f"Where: {it['location']}")
    if it["recurrence"]:
        lines.append(f"Repeats: {it['recurrence']}")
    details = json.loads(it["details"] or "{}")
    for line in details.get("changed_occurrences") or []:
        lines.append(f"  {line}")
    return "\n".join(lines)


def _task_text(it) -> str:
    if it["item_type"] != "task":
        return ""
    d = json.loads(it["details"] or "{}")
    lines = []
    for key, label in (("start", "Start date"), ("due", "Due date"), ("completed", "Date completed")):
        if d.get(key):
            lines.append(f"{label}: {_day(d[key])}")
    if d.get("status"):
        lines.append(f"Status: {d['status']}")
    if d.get("percent") is not None:
        lines.append(f"% complete: {d['percent']}%")
    if d.get("owner"):
        lines.append(f"Owner: {d['owner']}")
    if it["recurrence"]:
        lines.append(f"Repeats: {it['recurrence']}")
    return "\n".join(lines)


def _list_text(it, recips) -> str:
    if it["item_type"] != "distlist":
        return ""
    members = [r for r in recips if r["kind"] == "member"]
    lines = [f"Members ({len(members)}):"]
    for r in members:
        lines.append(f"- {r['name']} <{r['email']}>" if r["email"] and r["name"] != r["email"] else f"- {r['name'] or r['email']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------- iCalendar / vCard text
def _clean_text(s: str) -> str:
    """One kind of line break (LF) and no other control characters: a bare CR could otherwise
    start a new property in a .ics or .vcf file."""
    return _TEXT_CTRL.sub("", (s or "").replace("\r\n", "\n").replace("\r", "\n"))


def _ics_escape(s: str) -> str:
    return _clean_text(s).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _param(s: str) -> str:
    """A property parameter value (e.g. CN=...): no quotes or control characters, quoted."""
    return '"' + _CTRL.sub(" ", s or "").replace('"', "'").strip() + '"'


def _fold(line: str) -> str:
    """Fold a content line at 75 octets (RFC 5545 3.1 / RFC 6350 3.2) without splitting a character."""
    data = line.encode("utf-8")
    if len(data) <= 75:
        return line
    out, cur, size, limit = [], [], 0, 75
    for ch in line:
        n = len(ch.encode("utf-8"))
        if size + n > limit:
            out.append("".join(cur))
            cur, size, limit = [], 0, 74  # continuation lines start with a space
        cur.append(ch)
        size += n
    out.append("".join(cur))
    return "\r\n ".join(out)


def _lines(lines: list[str]) -> bytes:
    return ("\r\n".join(_fold(x) for x in lines) + "\r\n").encode("utf-8")


def _ics_dt(d: datetime) -> str:
    return d.strftime("%Y%m%dT%H%M%S")


def _ics_date(d: datetime) -> str:
    return d.strftime("%Y%m%d")


def _tzid(tz: TimeZone) -> str:
    name = re.sub(r'[^\w ./()+-]', "", tz.name or "").strip()
    return name[:60] or "Outlook time zone"


def _offset(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    return f"{sign}{minutes // 60:02d}{minutes % 60:02d}"


def _vtimezone(tz: TimeZone, tzid: str, year: int) -> list[str]:
    r = tz.rule_for(year)
    std_off = -(r["bias"] + r["std_bias"])
    dst_off = -(r["bias"] + r["dst_bias"])
    lines = ["BEGIN:VTIMEZONE", f"TZID:{tzid}"]
    if tz.has_dst(year):
        onset_year = r.get("year", 0) if r.get("year", 0) >= 1900 else min(1970, year)
        for kind, st, frm, to in (("STANDARD", r["std"], dst_off, std_off), ("DAYLIGHT", r["dst"], std_off, dst_off)):
            onset = _transition(tuple(st), onset_year)
            if onset is None:
                continue
            lines += [f"BEGIN:{kind}", f"DTSTART:{_ics_dt(onset)}", f"TZOFFSETFROM:{_offset(frm)}",
                      f"TZOFFSETTO:{_offset(to)}"]
            if not st[0]:  # a yearly rule ("second Sunday of March")
                week = st[3]
                lines.append(f"RRULE:FREQ=YEARLY;BYMONTH={st[1]};BYDAY={'-1' if week >= 5 else week}"
                             f"{['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA'][st[2] % 7]}")
            lines.append(f"END:{kind}")
    else:
        lines += ["BEGIN:STANDARD", "DTSTART:19700101T000000", f"TZOFFSETFROM:{_offset(std_off)}",
                  f"TZOFFSETTO:{_offset(std_off)}", "END:STANDARD"]
    lines.append("END:VTIMEZONE")
    return lines


def build_ics(it) -> bytes:
    """One calendar entry as an .ics file, with its repeat rule, cancelled and changed occurrences."""
    try:
        cal = json.loads(it["cal_data"]) if it["cal_data"] else None
    except (IndexError, KeyError, ValueError):
        cal = None
    start, end = parse_iso(it["start_at"]), parse_iso(it["end_at"])
    uid = f"pstviewer-{it['id']}@pst-viewer.local"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    head = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//PST Viewer//EN", "CALSCALE:GREGORIAN"]
    event = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}"]
    overrides: list[list[str]] = []
    tz = TimeZone.from_dict(cal.get("tz")) if cal else None
    tzid = _tzid(tz) if tz else ""

    if it["all_day"] and start:
        # date-only values (UTC midnight of the day); DTEND is exclusive, as in Outlook
        event.append(f"DTSTART;VALUE=DATE:{_ics_date(start)}")
        if end and end > start:
            event.append(f"DTEND;VALUE=DATE:{_ics_date(end)}")
        if cal and cal.get("rrule"):
            rule = cal["rrule"]
            if cal.get("until"):
                rule += f";UNTIL={cal['until'].replace('-', '')}"
            event.append(f"RRULE:{rule}")
            if cal.get("cancelled"):
                event.append("EXDATE;VALUE=DATE:" + ",".join(d.replace("-", "") for d in cal["cancelled"]))
            for ch in cal.get("changed") or []:
                o, s, e = (parse_iso((ch.get(k) or "") + "Z") for k in ("original", "start", "end"))
                if not o or not s:
                    continue
                ov = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"RECURRENCE-ID;VALUE=DATE:{_ics_date(o)}",
                      f"DTSTART;VALUE=DATE:{_ics_date(s)}"]
                e_day = (e + timedelta(hours=12)).date() if e else None
                if e_day and e_day > s.date():
                    ov.append(f"DTEND;VALUE=DATE:{e_day.strftime('%Y%m%d')}")
                ov.append(f"SUMMARY:{_ics_escape(ch.get('subject') or it['subject'])}")
                loc = ch.get("location") or it["location"]
                if loc:
                    ov.append(f"LOCATION:{_ics_escape(loc)}")
                overrides.append(ov + ["END:VEVENT"])
    elif cal and cal.get("rrule") and tz and start:
        # a repeating event at a set time: in its own time zone, so daylight saving is right
        head += _vtimezone(tz, tzid, start.year)
        ls = tz.to_local(start)
        event.append(f"DTSTART;TZID={tzid}:{_ics_dt(ls)}")
        if end:
            event.append(f"DTEND;TZID={tzid}:{_ics_dt(tz.to_local(end))}")
        rule = cal["rrule"]
        if cal.get("until"):
            last = datetime.strptime(cal["until"], "%Y-%m-%d").replace(hour=ls.hour, minute=ls.minute, second=ls.second)
            rule += f";UNTIL={tz.to_utc(last).strftime('%Y%m%dT%H%M%SZ')}"
        event.append(f"RRULE:{rule}")
        if cal.get("cancelled"):
            event.append(f"EXDATE;TZID={tzid}:" + ",".join(
                _ics_dt(datetime.strptime(d, "%Y-%m-%d").replace(hour=ls.hour, minute=ls.minute, second=ls.second))
                for d in cal["cancelled"]))
        for ch in cal.get("changed") or []:
            o, s, e = (parse_iso((ch.get(k) or "") + "Z") for k in ("original", "start", "end"))
            if not o or not s:
                continue
            o = o.replace(hour=ls.hour, minute=ls.minute, second=ls.second)
            ov = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"RECURRENCE-ID;TZID={tzid}:{_ics_dt(o)}",
                  f"DTSTART;TZID={tzid}:{_ics_dt(s)}"]
            if e:
                ov.append(f"DTEND;TZID={tzid}:{_ics_dt(e)}")
            ov.append(f"SUMMARY:{_ics_escape(ch.get('subject') or it['subject'])}")
            loc = ch.get("location") or it["location"]
            if loc:
                ov.append(f"LOCATION:{_ics_escape(loc)}")
            overrides.append(ov + ["END:VEVENT"])
    else:
        if start:
            event.append(f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}")
        if end:
            event.append(f"DTEND:{end.strftime('%Y%m%dT%H%M%SZ')}")
        if cal and cal.get("rrule") and start:
            rule = cal["rrule"]
            if cal.get("until"):
                rule += f";UNTIL={cal['until'].replace('-', '')}T{start.strftime('%H%M%S')}Z"
            event.append(f"RRULE:{rule}")
            if cal.get("cancelled"):
                event.append("EXDATE:" + ",".join(f"{d.replace('-', '')}T{start.strftime('%H%M%S')}Z"
                                                  for d in cal["cancelled"]))
    event.append(f"SUMMARY:{_ics_escape(it['subject'])}")
    if it["location"]:
        event.append(f"LOCATION:{_ics_escape(it['location'])}")
    desc = "\n".join(x for x in (f"Repeats: {it['recurrence']}" if it["recurrence"] else "", full_text(it)) if x)
    if desc:
        event.append(f"DESCRIPTION:{_ics_escape(desc[:20000])}")
    if it["sender_email"] and _EMAIL.match(_h(it["sender_email"])):
        event.append(f"ORGANIZER;CN={_param(it['sender_name'])}:mailto:{_h(it['sender_email'])}")
    lines = head + event + ["END:VEVENT"]
    for ov in overrides:
        lines += ov
    lines.append("END:VCALENDAR")
    return _lines(lines)


def _vcf_escape(s: str) -> str:
    return _clean_text(s).replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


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
        lines.append(f"BDAY:{_vcf_escape(str(d['birthday'])[:10])}")
    if d.get("web_page"):
        lines.append(f"URL:{_vcf_escape(d['web_page'])}")
    body = full_text(it)
    if body:
        lines.append(f"NOTE:{_vcf_escape(body[:5000])}")
    lines.append("END:VCARD")
    return _lines(lines)
