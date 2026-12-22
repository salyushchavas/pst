"""Text of an email saved as a file and attached to another email: .eml (MIME, read with the standard library's
email package) and Outlook .msg (a compound file, read with cfb.py). The text is the message's header lines, its
body, then each of its own attachments under an "[Attachment: name]" line, read by doctext like any other file
(so an attached email's attachments are reached too, within doctext's depth and size limits).

A web page saved as one file (.mht, MIME HTML) is read the same way: its HTML becomes text.

Nothing is run or fetched: an HTML body becomes plain text, an attached picture is only counted or OCR'd by doctext,
and a picture shown inside the message (a logo or signature its HTML refers to, hidden from Outlook's attachment
list) is counted on one line, not read, like the pictures inside the mailbox's own emails. A message with more MIME
parts than are ever read (MAX_PARTS) is cut before it is parsed, and the parts left out are counted."""

from __future__ import annotations

import email
import email.message
import email.policy
import re
import struct
from datetime import datetime, timedelta, timezone
from typing import Callable

from .cfb import CFBError, CompoundFile, Entry
from .htmlsafe import html_to_text

# read_child(data, name) -> (text, reason): reason is "" when the file was read, else a short plain phrase. It
# counts the files it could not read itself; on_unread(n) is called with the number of files this module leaves out
# (an embedded object, a link to a file elsewhere: 1; the attachments past MAX_ATTACHMENTS: all of them).
ReadChild = Callable[[bytes, str], "tuple[str, str]"]
OnUnread = Callable[[int], None]

MAX_ATTACHMENTS = 500
MAX_PARTS = MAX_ATTACHMENTS + 100   # MIME parts parsed from one .eml (all depths); the rest are only counted
MAX_DEPTH = 3               # emails attached inside attached emails, read this deep
_HEADERS = ("From", "To", "Cc", "Date", "Subject")


class MailError(ValueError):
    """The file is not an email this reader can open (code: failed, locked)."""

    def __init__(self, code: str = "failed"):
        self.code = code
        super().__init__(code)


def _section(name: str, text: str, reason: str) -> str:
    name = " ".join((name or "file").split())[:200]
    if reason:
        return f"[Attachment: {name} (not read: {reason})]"
    return f"[Attachment: {name}]\n{text}".rstrip()


# ------------------------------------------------------------------------------------------------------ .eml

def eml_text(data: bytes, read_child: ReadChild, on_unread: OnUnread) -> str:
    data, left = _cut_parts(data)
    try:
        msg = email.message_from_bytes(data, policy=email.policy.default)
    except Exception:
        raise MailError() from None
    if not any(msg.get(h) for h in ("From", "To", "Subject", "Date", "Message-ID", "Received", "MIME-Version")):
        raise MailError()
    text = _message_text(msg, read_child, on_unread, 0)
    if left:
        on_unread(left)
        text += f"\n\n[{left} more parts of this email not read: too many]"
    return text


_BOUNDARY = re.compile(rb'boundary\s*=\s*(?:"([^"\r\n]{1,200})"|([^\s;"]{1,200}))', re.I)
_DELIMITER = re.compile(rb"^--([^\r\n]{1,202}?)[ \t]*\r?$", re.M)


def _cut_parts(data: bytes) -> tuple[bytes, int]:
    """(data, 0), or data cut just before its (MAX_PARTS + 1)-th MIME part and the number of parts left out. The
    email package parses every part before any can be read (20,000 one-line attachments take about 20 seconds and
    600 MB), while only MAX_ATTACHMENTS of them are ever read, so a message with too many parts is cut first."""
    if data.count(b"\n--") <= MAX_PARTS:
        return data, 0
    bounds = {m.group(1) or m.group(2) for m in _BOUNDARY.finditer(data)}
    if not bounds:
        return data, 0
    starts = [m.start() for m in _DELIMITER.finditer(data) if m.group(1) in bounds]
    if len(starts) <= MAX_PARTS:
        return data, 0
    return data[:starts[MAX_PARTS]], len(starts) - MAX_PARTS


def _header(msg, name: str) -> str:
    try:
        value = msg.get(name)
        return " ".join(str(value).split()) if value is not None else ""
    except Exception:
        return ""


def _message_text(msg, read_child: ReadChild, on_unread: OnUnread, depth: int) -> str:
    lines = [f"{h}: {v}" for h in _HEADERS if (v := _header(msg, h))]
    body = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            content = part.get_content()
            body = html_to_text(content) if part.get_content_type() == "text/html" else str(content)
    except Exception:
        body = ""
    out = ["\n".join(lines), body.strip()]
    try:
        attachments = list(msg.iter_attachments())
    except Exception:
        attachments = []
    related = msg.get_content_type() == "multipart/related"     # a web page saved as one file (.mht) too
    shown: dict[str, int] = {}
    kept = []
    for part in attachments:
        kind = _shown_inside(part, related)
        if kind:
            shown[kind] = shown.get(kind, 0) + 1
        else:
            kept.append(part)
    attachments = kept
    for n, part in enumerate(attachments):
        if n >= MAX_ATTACHMENTS:
            on_unread(len(attachments) - n)
            out.append(f"[{len(attachments) - n} more attachments not read: too many]")
            break
        name = part.get_filename() or ""
        if part.get_content_type() == "message/rfc822":
            inner = part.get_payload()
            inner = inner[0] if isinstance(inner, list) and inner else inner
            if isinstance(inner, email.message.Message):
                label = name or _header(inner, "Subject") or "attached email"
                if depth >= MAX_DEPTH:
                    on_unread(1)
                    out.append(_section(label, "", "an email inside too many other emails"))
                else:
                    out.append(_section(label, _message_text(inner, read_child, on_unread, depth + 1), ""))
                continue
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            payload = b""
        if not name:
            sub = part.get_content_subtype() or "bin"
            name = f"attachment-{n + 1}.{sub}"
        text, reason = read_child(payload, name)
        out.append(_section(name, text, reason))
    out.append(_shown_line(shown))
    return "\n\n".join(p for p in out if p)


_PAGE_FILES = ("text/css", "text/javascript", "application/javascript", "application/x-javascript")


def _shown_inside(part, related: bool) -> str:
    """"picture" for a picture shown inside the message (a logo or signature the HTML body refers to by its
    Content-ID, a saved web page's image), "page file" for a saved web page's style sheet, script or font, else
    "" (an attachment, read like any file). These are counted, not read, like the pictures shown inside the
    mailbox's own emails (readability's inline_images)."""
    try:
        if part.get_content_disposition() == "attachment":
            return ""
        ctype = part.get_content_type()
        linked = bool(part.get("Content-ID")) or (related and bool(part.get("Content-Location")))
    except Exception:
        return ""
    if not linked:
        return ""
    if ctype.startswith("image/"):
        return "picture"
    if related and (ctype in _PAGE_FILES or ctype.startswith(("font/", "application/font", "application/x-font"))):
        return "page file"
    return ""


def _shown_line(shown: dict[str, int]) -> str:
    """One line naming what was shown inside the message and not read: "[2 pictures shown inside the message
    (logos, signatures) not read]"."""
    parts = []
    if shown.get("picture"):
        n = shown["picture"]
        parts.append(f"{n} {'picture' if n == 1 else 'pictures'} shown inside the message (logos, signatures)")
    if shown.get("page file"):
        n = shown["page file"]
        parts.append(f"{n} style or script {'file' if n == 1 else 'files'} of the page")
    return f"[{' and '.join(parts)} not read]" if parts else ""


# ------------------------------------------------------------------------------------------------------ .msg

_PT_UNICODE, _PT_STRING8, _PT_BINARY = 0x001F, 0x001E, 0x0102


def is_msg(doc: CompoundFile) -> bool:
    names = doc.names()
    return "__properties_version1.0" in names and any(n.startswith("__substg1.0_") for n in names)


def msg_text(doc: CompoundFile, read_child: ReadChild, on_unread: OnUnread) -> str:
    try:
        return _msg(doc, doc.entries[0], 32, read_child, on_unread, 0)
    except (CFBError, struct.error, IndexError):
        raise MailError() from None


def _props(doc: CompoundFile, base: Entry, header: int) -> dict[int, int]:
    """Fixed-size properties (integers, times) by property id, from the __properties_version1.0 stream."""
    raw = doc.stream("__properties_version1.0", base) or b""
    out: dict[int, int] = {}
    for off in range(header, len(raw) - 15, 16):
        tag, _flags, value = struct.unpack_from("<IIQ", raw, off)
        out[tag] = value
    return out


def _string(doc: CompoundFile, base: Entry, prop: int, codepage: str) -> str:
    raw = doc.stream(f"__substg1.0_{prop:04X}{_PT_UNICODE:04X}", base)
    if raw is not None:
        return raw.decode("utf-16-le", "replace").rstrip("\x00")
    raw = doc.stream(f"__substg1.0_{prop:04X}{_PT_STRING8:04X}", base)
    if raw is not None:
        return raw.decode(codepage, "replace").rstrip("\x00")
    return ""


def _codepage(props: dict[int, int]) -> str:
    for tag in (0x3FFD0003, 0x3FDE0003):
        cp = props.get(tag)
        if cp:
            name = f"cp{cp & 0xFFFF}" if (cp & 0xFFFF) not in (65001, 20127) else \
                ("utf-8" if (cp & 0xFFFF) == 65001 else "ascii")
            try:
                "".encode(name)
                return name
            except LookupError:
                continue
    return "cp1252"


def _filetime(value: int | None) -> str:
    if not value:
        return ""
    try:
        when = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=value // 10)
    except (OverflowError, ValueError):
        return ""
    return when.strftime("%Y-%m-%d %H:%M UTC")


def _msg_body(doc: CompoundFile, base: Entry, codepage: str) -> str:
    text = _string(doc, base, 0x1000, codepage)
    if text.strip():
        return text
    html = doc.stream("__substg1.0_10130102", base)
    if html:
        return html_to_text(html.decode("utf-8", "replace") if b"\x00" not in html[:200]
                            else html.decode("utf-16-le", "replace"))
    html_s = _string(doc, base, 0x1013, codepage)
    if html_s.strip():
        return html_to_text(html_s)
    rtf = doc.stream("__substg1.0_10090102", base)
    if rtf:
        try:
            from compressed_rtf import decompress
            from striprtf.striprtf import rtf_to_text
            return rtf_to_text(decompress(rtf).decode("cp1252", "replace"), errors="ignore")
        except Exception:
            return ""
    return ""


def _msg(doc: CompoundFile, base: Entry, header: int, read_child: ReadChild, on_unread: OnUnread,
         depth: int) -> str:
    props = _props(doc, base, header)
    cp = _codepage(props)
    sender = _string(doc, base, 0x0C1A, cp)
    address = _string(doc, base, 0x5D01, cp) or _string(doc, base, 0x0C1F, cp)
    lines = []
    if sender or address:
        lines.append("From: " + (f"{sender} <{address}>" if sender and address and "@" in address else sender or address))
    for label, prop in (("To", 0x0E04), ("Cc", 0x0E03)):
        v = _string(doc, base, prop, cp)
        if v.strip():
            lines.append(f"{label}: {' '.join(v.split())}")
    when = _filetime(props.get(0x00390040) or props.get(0x0E060040))
    if when:
        lines.append(f"Date: {when}")
    subject = _string(doc, base, 0x0037, cp)
    if subject.strip():
        lines.append(f"Subject: {' '.join(subject.split())}")
    out = ["\n".join(lines), _msg_body(doc, base, cp).strip()]
    atts = [e for e in doc.children(base) if e.kind == 1 and e.name.lower().startswith("__attach_version1.0_")]
    shown = {"picture": 0}
    kept = []
    for att in atts:
        aprops = _props(doc, att, 8)
        acp = _codepage(aprops) if aprops else cp
        if _msg_inline_picture(doc, att, aprops, acp):
            shown["picture"] += 1
        else:
            kept.append((att, aprops, acp))
    for n, (att, aprops, acp) in enumerate(kept):
        if n >= MAX_ATTACHMENTS:
            on_unread(len(kept) - n)
            out.append(f"[{len(kept) - n} more attachments not read: too many]")
            break
        name = (_string(doc, att, 0x3707, acp) or _string(doc, att, 0x3704, acp)
                or _string(doc, att, 0x3001, acp) or f"attachment-{n + 1}")
        method = aprops.get(0x37050003, 1) & 0xFFFFFFFF
        obj = doc.find("__substg1.0_3701000D", att)
        if obj is not None and obj.kind == 1:
            if method == 5 or doc.find("__properties_version1.0", obj) is not None:
                if depth >= MAX_DEPTH:
                    on_unread(1)
                    out.append(_section(name, "", "an email inside too many other emails"))
                    continue
                out.append(_section(name, _msg(doc, obj, 24, read_child, on_unread, depth + 1), ""))
            else:
                on_unread(1)
                out.append(_section(name, "", "an embedded object that cannot be read here"))
            continue
        data = doc.stream("__substg1.0_37010102", att)
        if data is None:
            on_unread(1)
            out.append(_section(name, "", "a link to a file stored elsewhere" if method in (2, 3, 4, 7)
                                else "no file data in the email"))
            continue
        text, reason = read_child(data, name)
        out.append(_section(name, text, reason))
    out.append(_shown_line(shown))
    return "\n\n".join(p for p in out if p)


_PR_ATTACHMENT_HIDDEN = 0x7FFE000B
_PR_ATTACH_FLAGS = 0x37140003       # ATT_MHTML_REF (4): the HTML body refers to this attachment


def _msg_inline_picture(doc: CompoundFile, att: Entry, aprops: dict[int, int], acp: str) -> bool:
    """True for a picture shown inside the message (Outlook hides it from the attachment list, or the HTML body
    refers to it by its content id): counted like the mailbox's inline pictures, not read as an attachment."""
    shown = bool(aprops.get(_PR_ATTACHMENT_HIDDEN, 0) & 0xFF) or bool(aprops.get(_PR_ATTACH_FLAGS, 0) & 4) \
        or bool(_string(doc, att, 0x3712, acp).strip())
    if not shown:
        return False
    from .doctext import IMAGE_EXTS, magic
    mime = _string(doc, att, 0x370E, acp).strip().lower()
    name = (_string(doc, att, 0x3707, acp) or _string(doc, att, 0x3704, acp)).strip().lower()
    if mime.startswith("image/") or name.rsplit(".", 1)[-1] in IMAGE_EXTS:
        return True
    head = (doc.stream("__substg1.0_37010102", att) or b"")[:16]    # a picture saved without a picture name
    return magic(head) in ("png", "jpeg", "gif", "bmp", "tiff", "webp", "heic")


__all__ = ["MailError", "eml_text", "is_msg", "msg_text"]
