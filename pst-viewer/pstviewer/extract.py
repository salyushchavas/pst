"""Read every item of a PST/OST with libpff (pypff) into the temporary mail.db."""

from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import json
import logging
import os
import re
import time
import uuid
import zlib
from datetime import timedelta
from email.parser import HeaderParser
from pathlib import Path
from typing import Callable

import pypff

from . import blockcheck, classify, htmlsafe, pstfile, store, triage
from .blockcheck import FILE_DAMAGED, ITEM_DAMAGED
from .mapi import (PS_PUBLIC_STRINGS, PSETID_ADDRESS, PSETID_APPOINTMENT, PSETID_COMMON,
                   PSETID_NOTE, PSETID_TASK, NamedMap, Props, Recurrence, TimeZone, codec_for, date_only,
                   decode_bytes, fmt_day, minutes_to_datetime, parse_iso, parse_one_off, wrapped_entry_nid,
                   wrapped_inner_one_off)

log = logging.getLogger("pstviewer.extract")
for noisy in ("RTFDE", "RTFDE.text_extraction", "RTFDE.grammar"):
    logging.getLogger(noisy).setLevel(logging.CRITICAL)

MAX_BODY_TEXT = 1_000_000      # characters of the body kept in the search index per item
                               # (longer bodies are kept in full, compressed, for downloads)
MAX_EXCEPTION_LINES = 50       # changed/cancelled occurrences listed in words per recurring event
MAX_RTF_FOR_HTML = 8_000_000   # bytes; very large RTF bodies fall back to plain text
MAX_SIGNED_MIME = 50_000_000   # bytes of a clear-signed S/MIME container we unpack
SIZE_SLACK = 4096              # an attached file's stated size counts its name and other details too, a few hundred bytes

SOURCE_GONE = ("The file could not be reached any more while it was read: the drive or network folder it is on may have been "
               "disconnected. Connect it again, then open the file again.")

SKIP_CLASS_PREFIXES = (
    "ipm.microsoft.scheduledata", "ipm.configuration", "ipm.extendedrule", "ipm.rule",
    "ipm.conversationaction", "ipm.aggregation", "ipm.network", "ipm.microsoft.fid",
    "ipm.microsoft.custom", "ipm.contentclassdef", "ipm.conversationsettings",
    "ipc.microsoft", "ipm.microsoft.mailbox", "ipm.storagequota",
)

FOLDER_KINDS = {
    "ipf.note": "mail", "ipf.appointment": "calendar", "ipf.contact": "contacts",
    "ipf.task": "tasks", "ipf.stickynote": "notes", "ipf.journal": "journal",
}

NID_TYPE_SEARCH_FOLDER = 0x03   # [MS-PST] 2.2.2.1
FOLDER_SEARCH = 2               # PR_FOLDER_TYPE

ATTACH_METHODS = {0: "none", 1: "file", 2: "reference", 3: "reference", 4: "reference",
                  5: "email", 6: "ole", 7: "web"}

KIND_BY_EXT = {
    "pdf": "pdf",
    "doc": "word", "docx": "word", "docm": "word", "rtf": "word", "odt": "word", "dot": "word", "dotx": "word",
    "xls": "excel", "xlsx": "excel", "xlsm": "excel", "csv": "excel", "ods": "excel", "xlsb": "excel",
    "ppt": "powerpoint", "pptx": "powerpoint", "pps": "powerpoint", "ppsx": "powerpoint", "odp": "powerpoint",
    "jpg": "image", "jpeg": "image", "png": "image", "gif": "image", "bmp": "image", "tif": "image",
    "tiff": "image", "webp": "image", "heic": "image",
    "zip": "archive", "rar": "archive", "7z": "archive", "gz": "archive", "tar": "archive", "tgz": "archive",
    "ics": "calendar", "vcs": "calendar", "vcf": "contact",
    "msg": "email", "eml": "email",
    "txt": "text", "log": "text", "xml": "text", "json": "text", "htm": "text", "html": "text",
}

_SUBJECT_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|wg|sv|vs|antw|tr|rif|ref|res|enc)\s*(\[\d+\])?\s*[:：]\s*)+", re.I)
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([a-zA-Z0-9_.:-]+)""", re.I)
_CID_REF = re.compile(r"cid:([^\"'\s>)]+)", re.I)


def normalize_subject(s: str) -> str:
    return _SUBJECT_PREFIX.sub("", s or "").strip().lower()


def item_type_for(cls: str) -> str:
    c = (cls or "").lower()
    if c.startswith("ipm.schedule.meeting"):
        return "meeting"
    if c.startswith("ipm.appointment"):
        return "appointment"
    if c.startswith("ipm.contact") or c.startswith("ipm.abchperson"):
        return "contact"
    if c.startswith("ipm.distlist"):
        return "distlist"
    if c.startswith("ipm.task"):
        return "task"
    if c.startswith("ipm.stickynote"):
        return "note"
    if c.startswith("ipm.activity"):
        return "journal"
    if c.startswith("report."):
        return "report"
    if c.startswith("ipm.post"):
        return "post"
    if c.startswith("ipm.note") or c.startswith("ipm.outlook.recall") or c.startswith("ipm.sharing") or c == "ipm" or not c:
        return "mail"
    return "other"


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[1].lower() if addr and "@" in addr else ""


_IMCEA = re.compile(r"imcea([a-z]+)-(.*)@[^@]+$", re.I)
_PLUS_HEX = re.compile(r"\+([0-9a-fA-F]{2})")
_EMAIL_OK = re.compile(r"^[^\s@/<>\"]+@[^\s@/<>\"]+$")
_EMAIL_IN_TEXT = re.compile(r"[\w.+'%-]+@[\w-]+(?:\.[\w-]+)+")


def clean_address(addr: str) -> str:
    """Decode Exchange "IMCEA" encapsulated addresses, e.g.
    imceanotes-+22jim+20lokay+22+20+3clokay+40bigfoot+2ecom+3e+40enron@enron.com -> lokay@bigfoot.com

    In the encapsulation "+XX" is a hex-encoded character (so "+5F" is a real underscore) and a
    bare "_" stands for "/". Some converters also put the real address in front of the IMCEA text
    ("jim@x.comIMCEANOTES-...@enron.com"): that address wins."""
    addr = (addr or "").strip().strip("<>").strip("'\"")
    m = _IMCEA.search(addr)
    if m:
        before = addr[:m.start()].strip().strip("<>'\" ")
        if before and _EMAIL_OK.match(before):
            return before
        if m.group(1).lower() == "ex":
            return ""  # an Exchange directory name, not an email address
        inner = _PLUS_HEX.sub(lambda h: chr(int(h.group(1), 16)), m.group(2).replace("_", "/"))
        candidates = _EMAIL_IN_TEXT.findall(inner)
        return candidates[0] if candidates else ""
    # Old Exchange directory names (/o=org/ou=site/cn=recipients/cn=jsmith), bare names and
    # Lotus Notes names are not email addresses: keep only real ones, the display name stays.
    return addr if _EMAIL_OK.match(addr) else ""


def _ext(name: str) -> str:
    base = name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return base.rsplit(".", 1)[1].lower()[:12] if "." in base else ""


class Extractor:
    """Reads one PST/OST file into a mail.db in `work_dir`."""

    def __init__(self, source: Path, work_dir: Path, progress: Callable[[dict], None] | None = None, arriving=None):
        """arriving: the file as it comes in (readalong.Arrived), when it is read while it is still being uploaded."""
        self.source = Path(source)
        self.arriving = arriving
        self.work_dir = Path(work_dir)
        self.blobs = self.work_dir / "blobs"
        (self.blobs / "tmp").mkdir(parents=True, exist_ok=True)
        self.progress_cb = progress or (lambda p: None)
        self.done = 0
        self.total = 0
        self.errors = 0
        self.skipped = 0
        self.unreadable = 0
        self.damaged = 0        # items shown that say something of them could not be read whole
        self.blocks: blockcheck.Blocks | None = None
        self._own_file = self._read_from = None
        self.search_folder_items = 0
        self.orphans_unreadable = 0
        self._pending_members: list[tuple[int, int]] = []
        self._last_progress = 0.0
        self._pending = 0
        self._last_commit = 0.0

    # ------------------------------------------------------------------ progress
    def report(self, phase: str, force: bool = False, **extra):
        now = time.monotonic()
        if force or now - self._last_progress > 0.5:
            self._last_progress = now
            self.progress_cb({"phase": phase, "done": self.done, "total": self.total,
                              "errors": self.errors, **extra})

    # ------------------------------------------------------------------ main
    def run(self) -> dict:
        info = triage.inspect(self.source)
        if not info.get("ok"):
            raise UserFacingError(info.get("message", "This file cannot be opened."))
        self.report("opening", force=True)

        self.db = store.create(self.work_dir / "mail.db")
        self.pff = pypff.file()
        try:
            try:
                if self.arriving is not None:
                    given = pstfile.Outlook(self.arriving, self.arriving.get_size())
                else:
                    self._read_from = open(self.source, "rb", buffering=0)      # noqa: SIM115 - closed below
                    given = pstfile.Outlook(self._read_from, os.fstat(self._read_from.fileno()).st_size)
                self.pff.open_file_object(given)
            except Exception as exc:
                raise UserFacingError(
                    triage.cut_short(info) or "The file could not be opened. It may be damaged or not a complete Outlook data file.") from exc
            self._open_check()
            return self._run(info)
        finally:
            if self._own_file is not None:
                self._own_file.close()
                self._own_file = self.blocks = None
            # Release the file at once: on Windows an open handle stops the uploaded copy being deleted.
            try:
                self.pff.close()
            except Exception:
                pass
            self.pff = None
            if self._read_from is not None:
                self._read_from.close()
                self._read_from = None
            try:
                self.db.close()
            except Exception:
                pass

    def _open_check(self) -> None:
        """The checksums of what is read are compared as well (blockcheck), where the format allows it."""
        try:
            if self.arriving is not None:
                again = getattr(self.arriving, "again", None)
                if again is None:
                    return
                self._own_file = again()
            else:
                self._own_file = open(self.source, "rb", buffering=0)       # noqa: SIM115 - closed by run()
            self.blocks = blockcheck.Blocks(self._own_file)
        except (blockcheck.CannotTell, OSError):
            self.blocks = None

    def _source_there(self) -> bool:
        """Can the file itself still be read? A drive that was pulled out gives errors for every item that is left."""
        if self.arriving is not None:
            return True
        try:
            with open(self.source, "rb", buffering=0) as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - 512))
                return len(f.read(512)) > 0
        except OSError:
            return False

    def _mark_damage(self, rec: dict) -> None:
        """Say on an item, and on its attached files, what of them is damaged in the file."""
        bad = self.blocks.damaged(rec["node_id"]) if self.blocks is not None and rec["node_id"] else None
        for att in rec["attachments"]:
            if bad and att.pop("node", None) in bad and not att.get("damaged"):
                att["damaged"] = True
                att["note"] = f"{att['note']} {FILE_DAMAGED}" if att.get("note") else FILE_DAMAGED
        if bad and (0 in bad or not any(a.get("damaged") for a in rec["attachments"])):
            note = rec["details"].get("note")
            rec["details"]["note"] = f"{note} {ITEM_DAMAGED}" if note else ITEM_DAMAGED
            rec["damaged"] = 1
        elif _any_damaged(rec):
            rec["damaged"] = 1
        self.damaged += rec.get("damaged", 0)

    def _run(self, info: dict) -> dict:
        # The database is temporary (deleted if reading fails), so skip disk syncs while building.
        # It stays in WAL mode so the viewer can read the first results while the rest is read.
        self.db.execute("PRAGMA synchronous=OFF")
        self.db.execute("PRAGMA wal_autocheckpoint=10000")
        self._last_commit = time.monotonic()
        try:
            cp = self.pff.ascii_codepage
            self.file_codepage = codec_for(cp) or "cp1252"
        except Exception:
            self.file_codepage = "cp1252"
        self.named = NamedMap(self.pff)
        self.np = self._named_ids()

        store_props = Props.of(self.pff.message_store) if self.pff.message_store is not None else Props(None)
        ipm_nid = _nid_from_entryid(store_props.raw(0x35E0))
        self.sent_nid = _nid_from_entryid(store_props.raw(0x35E4))
        self.deleted_nid = _nid_from_entryid(store_props.raw(0x35E3))
        pw = store_props.int(0x67FF)
        info["password_protected"] = bool(info.get("kind") == "PST" and pw not in (None, 0))
        info["display_name"] = store_props.str(0x3001)

        folders = self._collect_folders(ipm_nid)
        self.report("reading", force=True)
        for folder_id, pff_folder in folders:
            self._read_folder(folder_id, pff_folder)
        self._read_orphans()
        self.db.commit()
        self.report("finishing", force=True)
        stats = self._finalize(info)
        self.db.commit()
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.report("done", force=True)
        return stats

    def _named_ids(self) -> dict:
        n = self.named
        return {
            "keywords": n.pid(PS_PUBLIC_STRINGS, "Keywords"),
            "start": n.pid(PSETID_APPOINTMENT, 0x820D),
            "end": n.pid(PSETID_APPOINTMENT, 0x820E),
            "location": n.pid(PSETID_APPOINTMENT, 0x8208),
            "recurring": n.pid(PSETID_APPOINTMENT, 0x8223),
            "recur_text": n.pid(PSETID_APPOINTMENT, 0x8232),
            "all_day": n.pid(PSETID_APPOINTMENT, 0x8215),
            "busy": n.pid(PSETID_APPOINTMENT, 0x8205),
            "email1": n.pid(PSETID_ADDRESS, 0x8083),
            "email2": n.pid(PSETID_ADDRESS, 0x8093),
            "email3": n.pid(PSETID_ADDRESS, 0x80A3),
            "file_under": n.pid(PSETID_ADDRESS, 0x8005),
            "work_address": n.pid(PSETID_ADDRESS, 0x801B),
            "home_address": n.pid(PSETID_ADDRESS, 0x801A),
            "other_address": n.pid(PSETID_ADDRESS, 0x801C),
            "web_page": n.pid(PSETID_ADDRESS, 0x802B),
            "im": n.pid(PSETID_ADDRESS, 0x8062),
            "dl_name": n.pid(PSETID_ADDRESS, 0x8053),
            "dl_members": n.pid(PSETID_ADDRESS, 0x8055),
            "dl_oneoff": n.pid(PSETID_ADDRESS, 0x8054),
            "birthday_local": n.pid(PSETID_ADDRESS, 0x80DE),
            "anniversary_local": n.pid(PSETID_ADDRESS, 0x80DF),
            "recur_blob": n.pid(PSETID_APPOINTMENT, 0x8216),
            "tz_struct": n.pid(PSETID_APPOINTMENT, 0x8233),
            "tz_desc": n.pid(PSETID_APPOINTMENT, 0x8234),
            "tz_start": n.pid(PSETID_APPOINTMENT, 0x825E),
            "tz_end": n.pid(PSETID_APPOINTMENT, 0x825F),
            "tz_recur": n.pid(PSETID_APPOINTMENT, 0x8260),
            "task_start": n.pid(PSETID_TASK, 0x8104),
            "task_due": n.pid(PSETID_TASK, 0x8105),
            "task_status": n.pid(PSETID_TASK, 0x8101),
            "task_percent": n.pid(PSETID_TASK, 0x8102),
            "task_complete": n.pid(PSETID_TASK, 0x811C),
            "task_completed_at": n.pid(PSETID_TASK, 0x810F),
            "task_owner": n.pid(PSETID_TASK, 0x811F),
            "task_recur": n.pid(PSETID_TASK, 0x8116),
            "task_recurring": n.pid(PSETID_TASK, 0x8126),
            "flag_request": n.pid(PSETID_COMMON, 0x8530),
            "note_color": n.pid(PSETID_NOTE, 0x8B00),
        }

    # ------------------------------------------------------------------ folders
    def _collect_folders(self, ipm_nid: int | None) -> list:
        root = self.pff.get_root_folder()
        start = root
        if ipm_nid:
            found = _find_folder(root, ipm_nid)
            if found is not None:
                start = found
        self.folder_ids_by_nid: dict[int, int] = {}
        out = []
        next_id = [1]
        position = [0]

        def add(pff_folder, parent_id, depth, parent_path):
            fid = next_id[0]
            next_id[0] += 1
            try:
                name = pff_folder.name
            except Exception:
                name = None
            if depth == 0:
                name = "Mailbox"
            name = (name or "(no name)").strip() or "(no name)"
            path = name if depth <= 1 else f"{parent_path}/{name}"
            p = Props.of(pff_folder)
            cclass = (p.str(0x3613) or "").lower()
            kind = "mail"
            for prefix, k in FOLDER_KINDS.items():
                if cclass.startswith(prefix):
                    kind = k
                    break
            if depth == 0:
                kind = "root"
            try:
                nid = pff_folder.identifier
            except Exception:
                nid = None
            expected = p.int(0x3602)
            if (nid is not None and nid & 0x1F == NID_TYPE_SEARCH_FOLDER) or p.int(0x3601) == FOLDER_SEARCH:
                # A search folder only shows items that live in other folders: they are read there,
                # so its count must not be added to the number of items Outlook lists.
                kind = "search"
                self.search_folder_items += max(0, expected or 0)
                expected = None
            try:
                n_msgs = pff_folder.number_of_sub_messages
            except Exception:
                try:
                    n_msgs = max(0, pff_folder.number_of_sub_items - pff_folder.number_of_sub_folders)
                except Exception:
                    n_msgs = 0
            self.total += n_msgs
            if nid is not None:
                self.folder_ids_by_nid[nid] = fid
            self.db.execute(
                "INSERT INTO folders(id,parent_id,name,path,depth,kind,expected,position) VALUES(?,?,?,?,?,?,?,?)",
                (fid, parent_id, name, path if depth else "", depth, kind, expected, position[0]))
            position[0] += 1
            out.append((fid, pff_folder))
            try:
                n_sub = pff_folder.number_of_sub_folders
            except Exception:
                n_sub = 0
            for i in range(n_sub):
                try:
                    child = pff_folder.get_sub_folder(i)
                except Exception as exc:
                    self._error(fid, f"subfolder {i}", f"A subfolder could not be read: {exc}")
                    continue
                if depth < 60:
                    add(child, fid, depth + 1, path if depth else "")

        add(start, None, 0, "")
        self.db.commit()
        return out

    # ------------------------------------------------------------------ items
    def _folder_items(self, folder_id: int, pff_folder):
        """(count, getter, via_sub_items) for the items of one folder.

        libpff sometimes cannot build a folder's message list although the items themselves are
        fine (beck-s "Deleted Items"). Its generic sub-item list still works, so fall back to it."""
        try:
            return pff_folder.number_of_sub_messages, pff_folder.get_sub_message, False
        except Exception as exc:
            first = str(exc)[:200]
        try:
            n = pff_folder.number_of_sub_items
        except Exception as exc:
            self._error(folder_id, "folder", f"The list of items in this folder could not be read: {first} / {str(exc)[:200]}")
            return 0, None, False
        self._error(folder_id, "folder", "The list of items in this folder is damaged; its items were read one by one "
                                         f"instead ({first})")
        return n, pff_folder.get_sub_item, True

    def _read_folder(self, folder_id: int, pff_folder):
        n, get, via_sub_items = self._folder_items(folder_id, pff_folder)
        row = self.db.execute("SELECT path, expected FROM folders WHERE id=?", (folder_id,)).fetchone()
        folder_name, expected = row[0], row[1]
        read = skipped = failed = 0
        for i in range(n):
            try:
                item = get(i)
                if via_sub_items and isinstance(item, pypff.folder):
                    continue  # a folder's sub-items include its sub-folders
                rec = self._build(item, depth=0)
                if rec is None:
                    skipped += 1
                else:
                    self._mark_damage(rec)
                    if rec.get("damaged") and not self._source_there():
                        raise UserFacingError(SOURCE_GONE)
                    self._insert(rec, folder_id, None, "normal")
                    read += 1
            except UserFacingError:
                raise
            except Exception as exc:
                if not self._source_there():
                    raise UserFacingError(SOURCE_GONE) from exc
                failed += 1
                self._error(folder_id, f"item {i}", str(exc)[:300])
            self.done += 1
            self._pending += 1
            # Commit every couple of seconds (not every few hundred items): fewer, larger
            # transactions, while the viewer still sees new items often.
            if self._pending >= 50 and time.monotonic() - self._last_commit > 2.0:
                self.db.commit()
                self._pending = 0
                self._last_commit = time.monotonic()
            self.report("reading", folder=folder_name)
        found = read + skipped + failed
        missing = (expected - found) if expected is not None and expected > found else 0
        if missing:
            self._error(folder_id, "folder", f"Outlook lists {expected} items in this folder, but only {found} "
                                             f"could be found in the file; {missing} could not be read.")
        self.skipped += skipped
        self.unreadable += failed + missing
        self.db.execute("UPDATE folders SET done=1, skipped=?, errors=? WHERE id=?",
                        (skipped, failed + missing, folder_id))

    def _read_orphans(self):
        try:
            n = self.pff.number_of_orphan_items
        except Exception:
            return
        recovered_id = None
        for i in range(n):
            try:
                item = self.pff.get_orphan_item(i)
                if isinstance(item, pypff.folder):
                    continue
                p = Props.of(item)
                cls = p.str(0x001A)
                if not cls.lower().startswith(("ipm.", "report.")):
                    continue
                rec = self._build(item, depth=0)
                if rec is None:
                    continue
                if recovered_id is None:
                    recovered_id = self.db.execute("SELECT COALESCE(MAX(id),0)+1 FROM folders").fetchone()[0]
                    pos = self.db.execute("SELECT COALESCE(MAX(position),0)+1 FROM folders").fetchone()[0]
                    self.db.execute(
                        "INSERT INTO folders(id,parent_id,name,path,depth,kind,position,done) VALUES(?,?,?,?,?,?,?,1)",
                        (recovered_id, 1, "Recovered items", "Recovered items", 1, "recovered", pos))
                self._mark_damage(rec)
                self._insert(rec, recovered_id, None, "orphan")
            except Exception:
                # Orphans are leftovers of deleted items; damaged ones are expected and not an error.
                self.orphans_unreadable += 1

    def _error(self, folder_id, node, message):
        self.errors += 1
        self.db.execute("INSERT INTO errors(folder_id,node,message) VALUES(?,?,?)", (folder_id, node, message))

    def _build(self, item, depth: int) -> dict | None:
        """Turn one pypff object into a record (dict). Returns None for internal Outlook items
        and empty placeholders (the caller counts those as skipped)."""
        p = Props.of(item, self.named, self.file_codepage)
        np = self.np
        cls = p.str(0x001A) or "IPM.Note"
        cls_l = cls.lower()
        if cls_l.startswith(SKIP_CLASS_PREFIXES):
            return None
        itype = item_type_for(cls)
        notes: list[str] = []

        subject = p.str(0x0037)
        if subject[:1] == "\x01" and len(subject) >= 2:
            subject = subject[2:]
        subject = subject.strip()

        headers_text = p.str(0x007D)
        headers = None
        if headers_text:
            try:
                headers = HeaderParser(policy=email.policy.compat32).parsestr(headers_text)
            except Exception:
                headers = None

        sender_name = p.str(0x0C1A) or p.str(0x0042)
        sender_email = _smtp(p, 0x5D01, 0x0C1E, 0x0C1F) or _smtp(p, 0x5D02, 0x0064, 0x0065)
        x500 = ""
        if not sender_email and headers is not None and headers.get("From"):
            name2, addr2 = email.utils.parseaddr(str(headers.get("From")))
            if "@" in addr2:
                sender_email = addr2
                sender_name = sender_name or name2
        if not sender_email:
            raw_addr = p.str(0x0C1F) or p.str(0x0065)
            if "@" in raw_addr:
                sender_email = raw_addr
            else:
                x500 = raw_addr
        sender_email = clean_address(sender_email).lower()
        if not sender_name:
            sender_name = sender_email

        # recipients. pypff raises OSError (not AttributeError) when the recipient table is damaged,
        # so it is read inside try; the To/Cc/Bcc display text is the fallback.
        recips: list[tuple[str, str, str]] = []
        rc = None
        if _has(item, "recipients"):
            try:
                rc = item.recipients
            except Exception:
                rc = None
                notes.append("The recipient list of this item is damaged; recipients are taken from its To/Cc lines.")
        if rc is not None:
            try:
                for k in range(rc.number_of_record_sets):
                    rp = Props(rc.get_record_set(k), None, p.codepage)
                    kind = {1: "to", 2: "cc", 3: "bcc"}.get((rp.int(0x0C15) or 1) & 0x0F, "to")
                    rname = rp.str(0x3001) or rp.str(0x5FF6)
                    remail = (rp.str(0x39FE) or (rp.str(0x3003) if rp.str(0x3002).upper() == "SMTP" else "")).strip()
                    if not remail:
                        alt = rp.str(0x3003)
                        remail = alt if "@" in alt else ""
                    remail = clean_address(remail).lower()
                    recips.append((kind, rname or remail, remail))
            except Exception:
                recips = []
                notes.append("The recipient list of this item is damaged; recipients are taken from its To/Cc lines.")
        if not recips:
            for kind, prop in (("to", 0x0E04), ("cc", 0x0E03), ("bcc", 0x0E02)):
                for nm in (p.str(prop) or "").split(";"):
                    nm = nm.strip()
                    if nm:
                        recips.append((kind, nm, clean_address(nm).lower()))

        def fmt(kind):
            out = []
            for k, n, e in recips:
                if k == kind:
                    out.append(f"{n} <{e}>" if e and n and n.lower() != e else (n or e))
            return "; ".join(out)

        sent_at = p.time(0x0039)
        received_at = p.time(0x0E06)
        created = p.time(0x3007)
        modified = p.time(0x3008)
        flags = p.int(0x0E07) or 0
        flag_status = p.int(0x1090) or 0

        message_id = p.str(0x1035) or (str(headers.get("Message-ID", "")) if headers is not None else "")
        in_reply_to = p.str(0x1042) or (str(headers.get("In-Reply-To", "")) if headers is not None else "")
        conv_index = p.raw(0x0071) or b""
        topic = p.str(0x0070)
        if len(conv_index) >= 22:
            thread_key = "c:" + conv_index[6:22].hex()
        else:
            ns = normalize_subject(topic or subject)
            thread_key = ("t:" + ns) if ns else None

        categories = p.strings(np["keywords"]) if np["keywords"] else []

        # bodies
        body = self._bodies(item, p)

        # attachments
        attachments = []
        n_att = 0
        if _has(item, "number_of_attachments"):
            try:
                n_att = item.number_of_attachments
            except Exception as exc:
                n_att = 0
                attachments.append({"filename": "attachments", "method": "file", "size": 0, "mime": "", "damaged": True,
                                    "note": f"The attachment list of this item could not be read: {str(exc)[:120]}"})
        for a in range(n_att):
            try:
                attachments.append(self._attachment(item.get_attachment(a), a, depth))
            except Exception as exc:
                attachments.append({"filename": f"attachment-{a + 1}", "method": "file", "size": 0, "damaged": True,
                                    "note": f"Could not be read: {str(exc)[:120]}"})

        # S/MIME, IRM, PGP
        crypto = _crypto(cls_l, attachments, body["text"])
        if crypto == "smime-signed":
            self._unpack_signed(body, attachments)

        html_lower = body["html_raw"].lower() if body["html_raw"] else ""
        for att in attachments:
            att["ext"] = _ext(att["filename"])
            att["kind"] = KIND_BY_EXT.get(att["ext"], "email" if att["method"] == "email" else "other")
            cid = (att.get("content_id") or "").strip("<>")
            att["content_id"] = cid or None
            # Only a picture that the email text really shows is "inline" (and so not listed with the
            # attachments). Anything else, even when Outlook marks it hidden, stays visible.
            shown_in_body = bool(cid) and f"cid:{cid.lower()}" in html_lower
            att["inline"] = 1 if (shown_in_body and _is_image(att)) else 0
            if att.get("flags", 0) & 0x2 and itype in ("appointment", "meeting"):
                # afException: Outlook's own copy of a changed occurrence; it is described with
                # the recurrence (details "changed_occurrences"), so it is not listed as a file.
                att["inline"] = 1
                att["note"] = "A changed occurrence of this recurring event."

        real_atts = [a for a in attachments if not a["inline"]]
        size = p.int(0x0E08)

        rec = {
            "node_id": _safe(lambda: item.identifier),
            "item_type": itype,
            "message_class": cls,
            "subject": subject,
            "sender_name": sender_name,
            "sender_email": sender_email,
            "sender_domain": _domain(sender_email),
            "to_text": fmt("to"), "cc_text": fmt("cc"), "bcc_text": fmt("bcc"),
            "recipients": recips,
            "sent_at": sent_at, "received_at": received_at,
            "size": size,
            "importance": p.int(0x0017),
            "sensitivity": p.int(0x0036),
            "is_read": 1 if (flags & 0x01) else 0,
            "is_flagged": 1 if flag_status == 2 else 0,
            "categories": categories,
            "message_id": message_id.strip() or None,
            "in_reply_to": in_reply_to.strip() or None,
            "thread_key": thread_key,
            "headers": headers_text or None,
            "crypto": crypto,
            "attachments": attachments,
            "real_att_count": len(real_atts),
            "att_names": " ".join(a["filename"] for a in attachments),
            "member_nids": {},
            "cal_data": None,
            **body,
        }
        details: dict = {}
        extra: list[str] = []
        if x500:
            details["sender_x500"] = x500
        if itype in ("appointment", "meeting"):
            self._calendar(p, rec, details)
            extra.append(rec.get("location") or "")
        elif itype == "contact":
            details.update(_contact_details(p, np, subject))
            if not subject:
                rec["subject"] = details.get("name", "")
            emails = details.get("emails") or []
            if (cls_l.startswith("ipm.abchperson") and not rec["subject"] and not emails
                    and not any(details.get(k) for k in ("company", "phones", "first_name", "last_name", "addresses"))):
                return None  # Outlook.com "people suggestions" placeholder with nothing in it.
            if not rec["subject"] and emails:
                rec["subject"] = emails[0] if isinstance(emails[0], str) else str(emails[0])
            # A contact "is" the person it describes: show their own name and email, not the
            # mailbox owner who created the card.
            own = clean_address(emails[0]).lower() if emails else ""
            rec["sender_name"] = details.get("name") or rec["subject"] or own
            rec["sender_email"] = own
            rec["sender_domain"] = _domain(own)
            extra += _flatten(details)
        elif itype == "task":
            status_names = {0: "Not started", 1: "In progress", 2: "Completed", 3: "Waiting on someone else",
                            4: "Deferred"}
            # Outlook keeps task dates as a plain calendar day (midnight, no time zone).
            details.update({k: v for k, v in {
                "start": date_only(p.time(np["task_start"])),
                "due": date_only(p.time(np["task_due"])),
                "completed": date_only(p.time(np["task_completed_at"])) if p.bool(np["task_complete"]) else None,
                "status": status_names.get(p.int(np["task_status"])),
                "percent": int(round((p.float(np["task_percent"]) or 0) * 100)) if np["task_percent"] else None,
                "owner": p.str(np["task_owner"]) or None,
            }.items() if v not in (None, "")})
            if p.bool(np["task_recurring"]):
                recur = Recurrence.parse(p.raw(np["task_recur"]), p.codepage, appointment=False)
                rec["recurrence"] = recur.describe() if recur else "Recurring"
            extra += [details.get("owner") or "", details.get("status") or ""]
        elif itype == "note":
            color = p.int(np["note_color"])
            if color is not None:
                details["color"] = {0: "Blue", 1: "Green", 2: "Pink", 3: "Yellow", 4: "White"}.get(color)
        elif itype == "distlist":
            details["list_name"] = p.str(np["dl_name"]) or subject
            rec["sender_name"] = details["list_name"] or rec["subject"]
            rec["sender_email"] = rec["sender_domain"] = ""
            for name, addr, nid in _dl_members(p, np):
                if nid is not None and not (name or addr):
                    rec["member_nids"][len(recips)] = nid
                recips.append(("member", name, addr))
            extra.append(details["list_name"])
        flag_text = p.str(np["flag_request"])
        if flag_text:
            details["flag"] = flag_text
        if notes:
            details["note"] = " ".join(dict.fromkeys(notes))
        rec["details"] = details
        rec["extra_text"] = "\n".join(x for x in extra if x)

        if itype in ("appointment", "meeting"):
            rec["date"] = rec.get("start_at") or created or sent_at
        elif itype in ("contact", "task", "note", "distlist", "journal"):
            rec["date"] = modified or created
        else:
            rec["date"] = received_at or sent_at or created or modified

        rec["tags"] = classify.smart_tags(message_class=cls, item_type=itype, sender_email=rec["sender_email"],
                                          headers=headers, crypto=crypto, size=size)
        rec["topics"] = classify.topics(subject, body["text"][:MAX_BODY_TEXT]) if itype in ("mail", "post", "meeting") else []
        return rec

    def _calendar(self, p: Props, rec: dict, details: dict) -> None:
        """Start, end, all-day and recurrence of an appointment or meeting."""
        np = self.np
        start = p.time(np["start"]) or p.time(0x0060)
        end = p.time(np["end"]) or p.time(0x0061)
        all_day = p.bool(np["all_day"])
        tz_desc = p.str(np["tz_desc"])
        tz = (TimeZone.from_definition(p.raw(np["tz_start"])) or TimeZone.from_definition(p.raw(np["tz_recur"]))
              or TimeZone.from_struct(p.raw(np["tz_struct"]), tz_desc) or TimeZone.from_description(tz_desc))
        tz_end = TimeZone.from_definition(p.raw(np["tz_end"])) or tz
        if tz is not None and tz_desc and tz.name != tz_desc:
            tz.name = tz.name or tz_desc
        if all_day:
            # Outlook stores an all-day event as local midnight converted to UTC. Keep the calendar
            # day the person meant: UTC midnight of that day, end exclusive (the day after).
            start = date_only(start, tz)
            end = date_only(end, tz_end)
            s_dt, e_dt = parse_iso(start), parse_iso(end)
            if s_dt and (e_dt is None or e_dt <= s_dt):
                end = (s_dt + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rec["start_at"], rec["end_at"] = start, end
        rec["all_day"] = 1 if all_day else 0
        rec["location"] = p.str(np["location"]) or None
        if tz_desc:
            details["time_zone"] = tz_desc
        busy = p.int(np["busy"])
        if busy is not None:
            details["show_as"] = {0: "Free", 1: "Tentative", 2: "Busy", 3: "Out of office", 4: "Working elsewhere"}.get(busy)

        flag = p.int(np["recurring"]) if np["recurring"] else None
        blob = p.raw(np["recur_blob"]) if np["recur_blob"] else None
        recur = None
        if blob and (flag is None or flag):
            recur = Recurrence.parse(blob, p.codepage, appointment=True)
        if recur is None:
            rec["recurrence"] = p.str(np["recur_text"]) or ("Recurring" if flag else None) or None
            return
        rec["recurrence"] = recur.describe()
        start_dt = parse_iso(start)
        if tz is None and not all_day and start_dt is not None and recur.start_offset is not None:
            # No time zone stored: work out the offset from the first occurrence's local start time.
            first = recur.first_day()
            if first is not None:
                local_first = first + timedelta(minutes=recur.start_offset)
                offset = round((local_first - start_dt).total_seconds() / 60 / 15) * 15
                if -14 * 60 <= offset <= 14 * 60:
                    tz = TimeZone([{"year": 0, "bias": -offset, "std_bias": 0, "dst_bias": 0,
                                    "std": [0] * 8, "dst": [0] * 8}], "")
        rec["cal_data"] = _recurrence_data(recur, tz, all_day, start_dt)
        lines = _exception_lines(recur, all_day)
        if lines:
            details["changed_occurrences"] = lines

    def _bodies(self, item, p: Props) -> dict:
        html_bytes = rtf_bytes = None
        is_message = _has(item, "html_body")
        # Text bodies are decoded from the MAPI property with the message's own code page
        # (PR_MESSAGE_CODEPAGE, then PR_INTERNET_CPID, then the file's code page) rather than
        # assumed to be UTF-8; pypff's accessor is only a fallback.
        text = p.body_text(0x1000, codec_for(p.int(0x3FDE)), self.file_codepage)
        if not text and is_message:
            plain = _safe(lambda: item.plain_text_body)
            if plain:
                text = plain.decode("utf-8", errors="replace") if isinstance(plain, bytes) else str(plain)
        html_vt = p.vtype(0x1013)
        html_text = p.body_text(0x1013) if html_vt == 0x001F else ""
        html_bytes = p.raw(0x1013) if html_vt in (0x0102, 0x001E) else None
        if not html_bytes and not html_text and is_message:
            html_bytes = _safe(lambda: item.html_body)
        if is_message:
            rtf_bytes = _safe(lambda: item.rtf_body)
        if not rtf_bytes:
            comp = p.raw(0x1009)
            if comp:
                try:
                    import compressed_rtf
                    rtf_bytes = compressed_rtf.decompress(comp)
                except Exception:
                    rtf_bytes = None
        text = text.replace("\x00", "")

        html_raw = ""
        kind = "none"
        if html_text.strip():
            html_raw, kind = html_text, "html"
        elif html_bytes:
            html_raw = _decode_html(html_bytes, p.int(0x3FDE))
            kind = "html"
        if not html_raw and rtf_bytes:
            html_from_rtf, text_from_rtf = _rtf(rtf_bytes)
            if html_from_rtf:
                html_raw, kind = html_from_rtf, "rtf-html"
            elif text_from_rtf and not text:
                text, kind = text_from_rtf, "rtf"
        if html_raw.strip():
            safe_html, remote = htmlsafe.sanitize(html_raw)
            if not text:
                text = htmlsafe.html_to_text(html_raw)
        elif text.strip():
            safe_html, remote = htmlsafe.text_to_html(text), 0
            kind = kind if kind != "none" else "text"
        else:
            safe_html, remote = None, 0
        return {
            "body_kind": kind if (html_raw or text) else "none",
            "body_html": safe_html,
            "html_raw": html_raw,
            "remote_images": remote,
            "text": text,  # the whole text; only the search index copy is shortened
            "preview": htmlsafe.preview(text[:4000]),
        }

    def _attachment(self, at, index: int, depth: int) -> dict:
        ap = Props.of(at, None, self.file_codepage)
        method = ATTACH_METHODS.get(ap.int(0x3705) or 1, "file")
        filename = (ap.str(0x3707) or ap.str(0x3704) or ap.str(0x3001) or "").strip()
        filename = filename.replace("\x00", "").replace("/", "_").replace("\\", "_") or f"attachment-{index + 1}"
        att = {
            "filename": filename[:255],
            "mime": (ap.str(0x370E) or "").lower()[:100],
            "method": method,
            "content_id": ap.str(0x3712) or None,
            "hidden": ap.bool(0x7FFE),
            "flags": ap.int(0x7FFD) or 0,  # PidTagAttachmentFlags
            "size": 0,
            "blob": None,
            "note": None,
            "node": _safe(lambda: at.identifier),
        }
        if method in ("file", "ole"):
            size = _safe(lambda: at.size) or 0
            if size > 0:
                att["blob"], att["size"] = self._save_stream(at, size)
                if att["size"] < size:
                    # the mailbox gave less than the file's size: the stored copy (and its download) is short
                    att["damaged"] = True
                    att["note"] = (f"Only {att['size']:,} of {size:,} bytes of this file could be read from the "
                                   "mailbox: it may be incomplete.")
            if not att["note"]:
                # where its content is damaged libpff gives nothing, or less, and no error: the stated size tells
                stated = (ap.int(0x0E20) or 0) - sum(len(ap.raw(e) or b"") for e in ap.entries if e != 0x3701)
                if stated - att["size"] > SIZE_SLACK:
                    att["damaged"] = True
                    att["note"] = (f"Only {att['size']:,} of about {stated:,} bytes of this file could be read from the "
                                   "mailbox: it is damaged there.")
        elif method == "email":
            att["size"] = _safe(lambda: at.size) or 0
            sub = None
            try:
                if at.number_of_sub_items > 0:
                    sub = at.get_sub_item(0)
            except Exception:
                sub = None
            if sub is not None and depth < 5:
                try:
                    child = self._build(sub, depth + 1)
                except Exception:
                    child = None
                if child is not None:
                    child["damaged"] = 1 if _any_damaged(child) else 0
                    att["embedded"] = child
                    if not att["filename"].lower().endswith((".msg", ".eml")):
                        att["filename"] = (child.get("subject") or "Attached email")[:200]
            if "embedded" not in att:
                att["note"] = "An attached Outlook item that this viewer cannot open."
        else:
            path = ap.str(0x370D) or ap.str(0x3708)
            att["note"] = "A link to a file stored elsewhere (not inside this mailbox)" + (f": {path}" if path else ".")
        return att

    def _save_stream(self, at, size: int) -> tuple[str | None, int]:
        h = hashlib.sha256()
        tmp = self.blobs / "tmp" / uuid.uuid4().hex
        written = 0
        try:
            at.seek_offset(0, os.SEEK_SET)
        except Exception:
            pass
        try:
            with open(tmp, "wb") as out:
                while written < size:
                    chunk = at.read_buffer(min(1 << 20, size - written))
                    if not chunk:
                        break
                    h.update(chunk)
                    out.write(chunk)
                    written += len(chunk)
        except BaseException:
            tmp.unlink(missing_ok=True)      # a read that failed part-way leaves no temporary file behind
            raise
        return self._commit_blob(tmp, h.hexdigest()), written

    def save_bytes(self, data: bytes) -> str:
        h = hashlib.sha256(data).hexdigest()
        tmp = self.blobs / "tmp" / uuid.uuid4().hex
        tmp.write_bytes(data)
        return self._commit_blob(tmp, h)

    def _commit_blob(self, tmp: Path, digest: str) -> str:
        final = self.blobs / digest[:2] / digest
        if final.exists():
            tmp.unlink(missing_ok=True)
        else:
            final.parent.mkdir(exist_ok=True)
            os.replace(tmp, final)
        return digest

    def _unpack_signed(self, body: dict, attachments: list):
        """Clear-signed S/MIME: Outlook keeps the whole signed MIME message as one attachment.
        Unpack it so the email text and its real attachments can be shown."""
        container = next((a for a in attachments if a.get("blob") and a["size"] <= MAX_SIGNED_MIME), None)
        if container is None:
            return
        try:
            data = (self.blobs / container["blob"][:2] / container["blob"]).read_bytes()
            msg = email.message_from_bytes(data, policy=email.policy.default)
            if msg.get_content_type() == "multipart/signed":
                parts = msg.get_payload()
                msg = parts[0] if parts else msg
            html_part = msg.get_body(preferencelist=("html",))
            text_part = msg.get_body(preferencelist=("plain",))
            new_atts = []
            for i, part in enumerate(msg.iter_attachments()):
                payload = part.get_payload(decode=True) or b""
                if part.get_content_type() in ("application/pkcs7-signature", "application/x-pkcs7-signature"):
                    continue
                new_atts.append({
                    "filename": (part.get_filename() or f"attachment-{i + 1}")[:255],
                    "mime": part.get_content_type(), "method": "file",
                    "content_id": (part.get("Content-ID") or "").strip("<>") or None,
                    "hidden": False, "blob": self.save_bytes(payload) if payload else None,
                    "size": len(payload), "note": None,
                })
            html_raw = html_part.get_content() if html_part is not None else ""
            text = text_part.get_content() if text_part is not None else ""
            if html_raw or text:
                if html_raw:
                    body["html_raw"] = html_raw
                    body["body_html"], body["remote_images"] = htmlsafe.sanitize(html_raw)
                    body["body_kind"] = "html"
                    text = text or htmlsafe.html_to_text(html_raw)
                else:
                    body["body_html"], body["body_kind"] = htmlsafe.text_to_html(text), "text"
                body["text"] = text
                body["preview"] = htmlsafe.preview(text[:4000])
                attachments[:] = new_atts
        except Exception:
            return

    # ------------------------------------------------------------------ write
    def _insert(self, rec: dict, folder_id: int, parent_id: int | None, provenance: str) -> int:
        text = rec["text"]
        body_text = text[:MAX_BODY_TEXT]
        # Very long bodies: the search index keeps the first MAX_BODY_TEXT characters, the whole
        # text is kept compressed so downloads (.eml) are complete.
        body_full = zlib.compress(text.encode("utf-8", "surrogatepass"), 6) if len(text) > MAX_BODY_TEXT else None
        recipients_text = " ".join(f"{n} {e}" for _, n, e in rec["recipients"])
        sender_text = f'{rec["sender_name"]} {rec["sender_email"]}'.strip()
        dup_key = quality = None
        if parent_id is None and rec["message_id"] and rec["item_type"] in ("mail", "meeting", "post", "report"):
            dup_key, quality = _dup_signature(rec)
        cur = self.db.execute(
            """INSERT INTO items(folder_id,node_id,parent_item_id,provenance,item_type,message_class,subject,
               sender_name,sender_email,sender_domain,sender_text,to_text,cc_text,bcc_text,recipients_text,
               sent_at,received_at,date,size,importance,sensitivity,is_read,is_flagged,att_count,att_names,
               categories,message_id,in_reply_to,thread_key,body_kind,body_text,body_full,body_html,raw_html,
               remote_images,preview,headers,crypto,tags,topics,start_at,end_at,location,recurrence,all_day,
               details,extra_text,cal_data,dup_key,quality,damaged)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (folder_id, rec["node_id"], parent_id, provenance, rec["item_type"], rec["message_class"],
             rec["subject"], rec["sender_name"], rec["sender_email"], rec["sender_domain"], sender_text,
             rec["to_text"], rec["cc_text"], rec["bcc_text"], recipients_text,
             rec["sent_at"], rec["received_at"], rec["date"], rec["size"], rec["importance"],
             rec["sensitivity"], rec["is_read"], rec["is_flagged"], rec["real_att_count"], rec["att_names"],
             json.dumps(rec["categories"]), rec["message_id"], rec["in_reply_to"], rec["thread_key"],
             rec["body_kind"], body_text, body_full, rec["body_html"],
             zlib.compress(rec["html_raw"].encode("utf-8", "surrogatepass"), 6) if rec["html_raw"] else None,
             rec["remote_images"], rec["preview"], rec["headers"], rec["crypto"],
             json.dumps(rec["tags"]), json.dumps(rec["topics"]),
             rec.get("start_at"), rec.get("end_at"), rec.get("location"), rec.get("recurrence"),
             rec.get("all_day", 0), json.dumps(rec["details"]), rec.get("extra_text", ""),
             json.dumps(rec["cal_data"]) if rec.get("cal_data") else None, dup_key, quality, rec.get("damaged", 0)))
        item_id = cur.lastrowid
        self.db.execute(
            "INSERT INTO fts(rowid,subject,sender_text,recipients_text,body_text,att_names,extra_text) VALUES(?,?,?,?,?,?,?)",
            (item_id, rec["subject"], sender_text, recipients_text, body_text, rec["att_names"],
             rec.get("extra_text", "")))
        if rec.get("member_nids"):
            for pos, (k, n, e) in enumerate(rec["recipients"]):
                c = self.db.execute("INSERT INTO recipients(item_id,kind,name,email) VALUES(?,?,?,?)", (item_id, k, n, e))
                if pos in rec["member_nids"]:
                    self._pending_members.append((c.lastrowid, rec["member_nids"][pos]))
        elif rec["recipients"]:
            self.db.executemany("INSERT INTO recipients(item_id,kind,name,email) VALUES(?,?,?,?)",
                                [(item_id, k, n, e) for k, n, e in rec["recipients"]])
        for pos, att in enumerate(rec["attachments"]):
            embedded_id = None
            if att.get("embedded") is not None:
                embedded_id = self._insert(att["embedded"], folder_id, item_id, "attached")
            self.db.execute(
                """INSERT INTO attachments(item_id,position,filename,ext,mime,size,blob,method,content_id,inline,kind,
                   embedded_item_id,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item_id, pos, att["filename"], att.get("ext", ""), att.get("mime", ""), att.get("size", 0),
                 att.get("blob"), att["method"], att.get("content_id"), att.get("inline", 0),
                 att.get("kind", "other"), embedded_id, att.get("note")))
        return item_id

    # ------------------------------------------------------------------ finish
    def _finalize(self, info: dict) -> dict:
        db = self.db
        db.execute("""UPDATE folders SET
                        count=(SELECT COUNT(*) FROM items i WHERE i.folder_id=folders.id AND i.parent_item_id IS NULL),
                        unread=(SELECT COUNT(*) FROM items i WHERE i.folder_id=folders.id AND i.parent_item_id IS NULL
                                AND i.is_read=0 AND i.item_type IN ('mail','meeting','report','post'))""")
        rows = db.execute("SELECT id, parent_id, count FROM folders ORDER BY depth DESC").fetchall()
        totals = {r["id"]: r["count"] for r in rows}
        for r in rows:
            if r["parent_id"] is not None and r["parent_id"] in totals:
                totals[r["parent_id"]] += totals[r["id"]]
        db.executemany("UPDATE folders SET total=? WHERE id=?", [(v, k) for k, v in totals.items()])

        # Distribution list members that only point at a contact in this file.
        for rowid, nid in self._pending_members:
            c = db.execute("""SELECT subject, sender_name, sender_email FROM items WHERE node_id=? AND parent_item_id IS NULL
                              AND item_type IN ('contact','distlist') LIMIT 1""", (nid,)).fetchone()
            if c is not None:
                db.execute("UPDATE recipients SET name=?, email=? WHERE rowid=?",
                           (c["sender_name"] or c["subject"] or "", c["sender_email"] or "", rowid))

        owner = self._guess_owner()
        if owner:
            odomain = _domain(owner)
            internal_ok = odomain and not classify.is_public_domain(odomain)
            db.execute(
                """UPDATE items SET direction = CASE
                     WHEN sender_email = :o THEN 'sent'
                     WHEN sender_email = '' THEN ''
                     WHEN :internal AND sender_domain = :d THEN 'internal'
                     ELSE 'external' END
                   WHERE item_type IN ('mail','meeting','report','post')""",
                {"o": owner, "d": odomain, "internal": 1 if internal_ok else 0})
        # Exact copies only: same Message-ID, subject, text, sent time, sender and attachments.
        # The most complete copy (headers, recipients, formatted text ...) is the one that is kept.
        db.execute("""WITH r AS (SELECT id, FIRST_VALUE(id) OVER (PARTITION BY dup_key ORDER BY quality DESC, id) AS first
                                FROM items WHERE dup_key IS NOT NULL)
                      UPDATE items SET dup_of = r.first FROM r WHERE items.id = r.id AND r.first <> items.id""")
        db.execute("""WITH r AS (SELECT id, COUNT(*) OVER (PARTITION BY thread_key) AS n
                                FROM items WHERE thread_key IS NOT NULL AND parent_item_id IS NULL AND dup_of IS NULL)
                      UPDATE items SET thread_size = r.n FROM r WHERE items.id = r.id""")

        counts = {r[0]: r[1] for r in db.execute(
            "SELECT item_type, COUNT(*) FROM items WHERE parent_item_id IS NULL GROUP BY item_type")}
        n_att = db.execute("SELECT COUNT(*) FROM attachments WHERE inline=0").fetchone()[0]
        expected = db.execute("SELECT COALESCE(SUM(expected),0) FROM folders WHERE expected IS NOT NULL "
                              "AND kind <> 'search'").fetchone()[0]
        read = db.execute("SELECT COUNT(*) FROM items WHERE parent_item_id IS NULL AND provenance='normal'").fetchone()[0]
        stats = {
            "file": info,
            "owner_email": owner,
            "item_counts": counts,
            "items": sum(counts.values()),
            "attachments": n_att,
            "folders": db.execute("SELECT COUNT(*) FROM folders").fetchone()[0],
            "errors": self.errors,
            # Reconciliation: outlook_reported_items = read + skipped + unreadable
            "outlook_reported_items": expected,
            "read": read,
            "skipped": self.skipped,
            "unreadable": self.unreadable,
            "damaged": self.damaged,
            "checked": self.blocks is not None,     # were the file's own checksums compared?
            "search_folder_items": self.search_folder_items,
            "duplicates": db.execute("SELECT COUNT(*) FROM items WHERE dup_of IS NOT NULL").fetchone()[0],
            "recovered_items": db.execute("SELECT COUNT(*) FROM items WHERE provenance='orphan'").fetchone()[0],
            "skipped_internal": self.skipped,
            "orphans_unreadable": self.orphans_unreadable,
            "parser": f"libpff {pypff.get_version()}",
        }
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('stats',?)", (json.dumps(stats),))
        db.execute("INSERT INTO fts(fts) VALUES('optimize')")
        return stats

    def _guess_owner(self) -> str:
        db = self.db
        sent_ids = []
        if self.sent_nid and self.sent_nid in self.folder_ids_by_nid:
            sent_ids.append(self.folder_ids_by_nid[self.sent_nid])
        sent_ids += [r[0] for r in db.execute(
            "SELECT id FROM folders WHERE lower(name) IN ('sent items','sent mail','sent','sent messages',"
            "'gesendete elemente','éléments envoyés','elementos enviados','posta inviata','verzonden items')")]
        if sent_ids:
            q = ",".join("?" * len(sent_ids))
            row = db.execute(f"""SELECT sender_email, COUNT(*) n FROM items WHERE folder_id IN ({q})
                                 AND sender_email LIKE '%@%' GROUP BY 1 ORDER BY n DESC LIMIT 1""", sent_ids).fetchone()
            if row:
                return row[0]
        row = db.execute("""SELECT email, COUNT(*) n FROM recipients WHERE email LIKE '%@%' AND kind='to'
                            GROUP BY 1 ORDER BY n DESC LIMIT 1""").fetchone()
        return row[0] if row else ""


class UserFacingError(Exception):
    """An error whose message can be shown to the person as is."""


# ---------------------------------------------------------------------- helpers
def _any_damaged(rec: dict) -> bool:
    return any(a.get("damaged") or (a.get("embedded") or {}).get("damaged") for a in rec["attachments"])


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


def _has(obj, name: str) -> bool:
    """Whether a pypff object type offers an attribute, without reading it.

    hasattr() reads the value, and pypff raises OSError (not AttributeError) when the data is
    damaged, which hasattr() does not catch."""
    return hasattr(type(obj), name)


DISPLAYABLE_IMAGE_EXTS = {"png", "jpg", "jpeg", "jpe", "gif", "bmp", "webp"}
DISPLAYABLE_IMAGE_MIMES = {"image/png", "image/jpeg", "image/pjpeg", "image/jpg", "image/gif", "image/bmp",
                           "image/x-ms-bmp", "image/webp"}


def _is_image(att: dict) -> bool:
    """A picture a web browser can show inside the email text."""
    mime = (att.get("mime") or "").lower().split(";")[0].strip()
    return mime in DISPLAYABLE_IMAGE_MIMES or (not mime.startswith("image/") and att.get("ext") in DISPLAYABLE_IMAGE_EXTS) \
        or (mime.startswith("image/") and att.get("ext") in DISPLAYABLE_IMAGE_EXTS)


def _flatten(details: dict) -> list[str]:
    out: list[str] = []
    for v in details.values():
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, (list, tuple)):
            out += [str(x) for x in v if x]
        elif isinstance(v, dict):
            out += [str(x) for x in v.values() if x]
    return out


def _dl_members(p: Props, np: dict) -> list[tuple[str, str, int | None]]:
    """Members of a distribution list: (name, email, node id of the contact when only that is known).

    PidLidDistributionListOneOffMembers (0x8054) holds a one-off EntryID (name, address type,
    address) for every entry of PidLidDistributionListMembers (0x8055), which may instead point
    to a contact in the mailbox [MS-OXOCNTC 2.2.2.1]."""
    oneoffs = p.binaries(np["dl_oneoff"]) if np.get("dl_oneoff") else []
    members = p.binaries(np["dl_members"]) if np.get("dl_members") else []
    out = []
    for i in range(max(len(oneoffs), len(members))):
        info = parse_one_off(oneoffs[i]) if i < len(oneoffs) else None
        m = members[i] if i < len(members) else b""
        if info is None and m:
            info = parse_one_off(m) or wrapped_inner_one_off(m)
        nid = wrapped_entry_nid(m) if m else None
        if info is None and nid is None:
            continue
        name, atype, addr = info or ("", "", "")
        mail = clean_address(addr).lower() if addr and (atype.upper() in ("SMTP", "") or "@" in addr) else ""
        if mail and name.lower().endswith(f"({mail})"):
            # Outlook names one-off members "Ed Pfromer (epfromer@gmail.com)"
            name = name[: -(len(mail) + 2)].strip()
        out.append((name or mail, mail, nid))
    return out


def _local_iso(d) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S")


def _recurrence_data(recur: Recurrence, tz: TimeZone | None, all_day: bool, start_dt) -> dict:
    """What the .ics export needs to rebuild the series (local times are in the event's time zone)."""
    last = recur.last_day()
    changed = []
    for ex in recur.exceptions[:2000]:
        o, s, e = (minutes_to_datetime(ex.get(k, 0)) for k in ("original", "start", "end"))
        if o is None:
            continue
        changed.append({"original": _local_iso(o), "start": _local_iso(s) if s else None,
                        "end": _local_iso(e) if e else None, "subject": ex.get("subject"),
                        "location": ex.get("location")})
    return {
        "all_day": bool(all_day),
        "rrule": recur.rrule(),
        "until": last.date().isoformat() if last else None,
        "start_offset": recur.start_offset,
        "end_offset": recur.end_offset,
        "cancelled": [d.date().isoformat() for d in recur.cancelled_days()[:2000]],
        "changed": changed,
        "tz": tz.to_dict() if tz is not None else None,
    }


_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _exception_lines(recur: Recurrence, all_day: bool) -> list[str]:
    """Changed and cancelled occurrences in words, in the event's own time zone."""
    def day(d):
        return f"{_WEEKDAYS[d.weekday()]} {fmt_day(d)}"

    entries = [(d, f"{day(d)}: cancelled") for d in recur.cancelled_days()]
    for ex in recur.exceptions:
        o, s, e = (minutes_to_datetime(ex.get(k, 0)) for k in ("original", "start", "end"))
        if o is None:
            continue
        parts = []
        times = f" {s:%H:%M}–{e:%H:%M}" if (s and e and not all_day) else ""
        if s and s.date() != o.date():
            parts.append(f"moved to {day(s)}{times}")
        elif s and not all_day and (s != o or (e and recur.end_offset is not None
                                              and e != o.replace(hour=0, minute=0) + timedelta(minutes=recur.end_offset))):
            parts.append(f"time changed to{times}")
        if ex.get("subject"):
            parts.append(f'subject changed to "{ex["subject"]}"')
        if ex.get("location"):
            parts.append(f"location changed to {ex['location']}")
        entries.append((o, f"{day(o)}: " + (", ".join(parts) or "changed")))
    entries.sort(key=lambda x: x[0])
    lines = [t for _, t in entries[:MAX_EXCEPTION_LINES]]
    if len(entries) > MAX_EXCEPTION_LINES:
        lines.append(f"… and {len(entries) - MAX_EXCEPTION_LINES} more")
    return lines


def _att_fingerprint(a: dict) -> str:
    if a.get("blob"):
        return a["blob"]
    emb = a.get("embedded")
    if emb is not None:
        return "msg:" + hashlib.sha256((emb.get("subject", "") + "\x1f" + " ".join(emb.get("text", "").split()))
                                       .encode("utf-8", "surrogatepass")).hexdigest()
    return f"{a.get('filename', '')}:{a.get('size', 0)}:{a.get('note') or ''}"


def _dup_signature(rec: dict) -> tuple[str, str]:
    """(key, quality) for duplicate detection. Two items are copies of each other only when the
    key matches; among copies the highest quality one is kept as the original."""
    body = " ".join(rec["text"].split())
    parts = [rec["message_id"] or "", rec["subject"] or "",
             hashlib.sha256(body.encode("utf-8", "surrogatepass")).hexdigest(),
             rec["sent_at"] or "", rec["sender_email"] or "", (rec["sender_name"] or "").strip().lower(),
             "|".join(sorted(_att_fingerprint(a) for a in rec["attachments"]))]
    key = hashlib.sha256("\x1f".join(parts).encode("utf-8", "surrogatepass")).hexdigest()
    recips = rec["recipients"]
    quality = "%d%d%03d%05d%05d%010d" % (
        1 if rec.get("headers") else 0, 1 if rec.get("html_raw") else 0, min(rec["real_att_count"], 999),
        min(sum(1 for r in recips if r[2]), 99999), min(len(recips), 99999), min(len(rec["text"]), 9_999_999_999))
    return key, quality


def _smtp(p: Props, smtp_prop: int, type_prop: int, addr_prop: int) -> str:
    v = p.str(smtp_prop)
    if v and "@" in v:
        return v
    if p.str(type_prop).upper() == "SMTP":
        v = p.str(addr_prop)
        if "@" in v:
            return v
    return ""


def _nid_from_entryid(data: bytes | None) -> int | None:
    if not data or len(data) < 24:
        return None
    return int.from_bytes(data[20:24], "little")


def _find_folder(root, nid: int, limit: int = 5000):
    stack = [root]
    seen = 0
    while stack and seen < limit:
        f = stack.pop()
        seen += 1
        try:
            if f.identifier == nid:
                return f
            for i in range(f.number_of_sub_folders):
                stack.append(f.get_sub_folder(i))
        except Exception:
            continue
    return None


def _decode_html(data: bytes, internet_cp: int | None) -> str:
    data = data.rstrip(b"\x00")
    meta = _META_CHARSET.search(data[:4096])
    meta_codec = codec_for(meta.group(1).decode("ascii", "ignore")) if meta else None
    return decode_bytes(data, codec_for(internet_cp), meta_codec, "utf-8", "cp1252")


def _rtf(rtf_bytes: bytes) -> tuple[str, str]:
    """Return (html, text) from an RTF body; HTML only when the RTF wraps original HTML."""
    head = rtf_bytes[:2048]
    if b"\\fromhtml" in head and len(rtf_bytes) <= MAX_RTF_FOR_HTML:
        try:
            from RTFDE.deencapsulate import DeEncapsulator
            d = DeEncapsulator(rtf_bytes)
            d.deencapsulate()
            if d.content_type == "html" and d.html:
                h = d.html
                return (h.decode("utf-8", "replace") if isinstance(h, bytes) else h), ""
            if d.content_type == "text" and d.text:
                t = d.text
                return "", (t.decode("utf-8", "replace") if isinstance(t, bytes) else t)
        except Exception:
            pass
    try:
        from striprtf.striprtf import rtf_to_text
        return "", rtf_to_text(rtf_bytes.decode("latin-1"), errors="ignore").strip()
    except Exception:
        return "", ""


def _crypto(cls_l: str, attachments: list, text: str) -> str:
    names = {(a.get("filename") or "").lower() for a in attachments}
    mimes = {(a.get("mime") or "").lower() for a in attachments}
    if cls_l.endswith(".smime.multipartsigned") or cls_l.endswith("smime.multipartsigned"):
        return "smime-signed"
    if cls_l.startswith("ipm.note.secure.sign"):
        return "smime-signed"
    if cls_l.startswith("ipm.note.secure"):
        return "legacy-secure"
    if cls_l.endswith(".smime") or ".smime." in cls_l or "smime.p7m" in names or \
            mimes & {"application/pkcs7-mime", "application/x-pkcs7-mime"}:
        return "smime"
    if "message.rpmsg" in names or cls_l.startswith("ipm.note.rpmsg"):
        return "irm"
    if "-----BEGIN PGP MESSAGE-----" in text[:20000]:
        return "pgp"
    return ""


def _contact_details(p: Props, np: dict, subject: str) -> dict:
    d: dict = {}
    d["name"] = p.str(0x3001) or subject
    for key, prop in (("first_name", 0x3A06), ("last_name", 0x3A11), ("company", 0x3A16),
                      ("job_title", 0x3A17), ("department", 0x3A18)):
        v = p.str(prop)
        if v:
            d[key] = v
    emails = [e for e in (p.str(np["email1"]), p.str(np["email2"]), p.str(np["email3"])) if e and "@" in e]
    if emails:
        d["emails"] = emails
    phones = {}
    for label, prop in (("Business", 0x3A08), ("Business 2", 0x3A1B), ("Mobile", 0x3A1C), ("Home", 0x3A09),
                        ("Primary", 0x3A1A), ("Other", 0x3A1F), ("Business fax", 0x3A24),
                        ("Assistant", 0x3A2E), ("Pager", 0x3A21)):
        v = p.str(prop)
        if v:
            phones[label] = v
    if phones:
        d["phones"] = phones
    addresses = {}
    for label, key in (("Work", "work_address"), ("Home", "home_address"), ("Other", "other_address")):
        v = p.str(np[key])
        if v:
            addresses[label] = v
    if not addresses.get("Work"):
        parts = [p.str(x) for x in (0x3A29, 0x3A27, 0x3A28, 0x3A2A, 0x3A26)]
        if any(parts):
            addresses["Work"] = ", ".join(x for x in parts if x)
    if addresses:
        d["addresses"] = addresses
    for key, prop, local in (("birthday", 0x3A42, "birthday_local"), ("anniversary", 0x3A41, "anniversary_local")):
        # A calendar day: Outlook 2007+ also keeps it as local midnight (PidLidBirthdayLocal);
        # PidTagBirthday is local midnight converted to UTC, so round it to the nearest day.
        v = date_only(p.time(np[local]) if np.get(local) else None) or date_only(p.time(prop))
        if v:
            d[key] = v
    for key, nkey in (("web_page", "web_page"), ("im", "im"), ("file_as", "file_under")):
        v = p.str(np[nkey])
        if v:
            d[key] = v
    for key, v in list(d.items()):
        if isinstance(v, str):
            d[key] = _one_newline(v)
        elif isinstance(v, dict):
            d[key] = {k: _one_newline(x) for k, x in v.items()}
    return d


def _one_newline(s: str) -> str:
    return s.replace("\r\n", "\n").replace("\r", "\n").strip()
