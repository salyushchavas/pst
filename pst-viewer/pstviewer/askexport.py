"""Download an answer as Excel (4 sheets), CSV, PDF or Word.

The workbook stays traceable after the session is deleted: every Answer cell's sources are listed in Sources
(date, sender, recipients, subject, folder, attachment and the quote), and How this was made says what was
searched, read and checked. An unfinished answer is marked partial in the file name and in the Status row.
"""

from __future__ import annotations

import csv
import io
import re
import time
from datetime import date, datetime, timedelta, timezone

from . import askjob, docxdoc, pdfdoc, prompts, table, textutil, xlsx
from .askstore import STATIC_KINDS, AskStore, is_static
from .export import csv_cell

NOT_STATED = table.NOT_STATED
DONE_STATES = ("done",)
NOTE = ("Every value in Answer was copied from the email or attachment shown in Sources and checked by the program, "
        "or taken directly from an email header, a submission subject or a resume. Values that could not be checked "
        "are in Needs review. An email that states something false is reported as written; each row shows its "
        "source so you can check it.")
DIRECTORY_NOTE = "Built from email headers and attachments, no AI."
ALL = 10 ** 9
MAX_TZ_MIN = 14 * 60
SHEETS = ("Answer", "Sources", "Needs review", "How this was made")
SOURCE_HEADER = ["Row ID", "Column", "Value", "Quote", "Check", "Email date", "From", "To", "Subject", "Folder",
                 "Attachment"]
REVIEW_HEADER = ["About", "Field", "Value", "Why", "Quote", "Email date", "Subject"]


def _tz(tz_offset_min: int) -> timezone:
    return timezone(timedelta(minutes=max(-MAX_TZ_MIN, min(MAX_TZ_MIN, int(tz_offset_min or 0)))))


def _now_local(tz_offset_min: int) -> datetime:
    return datetime.fromtimestamp(time.time(), _tz(tz_offset_min))


def _state(store: AskStore) -> dict:
    ask_dir = getattr(store, "ask_dir", None) or getattr(store, "dir", None)
    if ask_dir is None:
        return {}
    try:
        return AskStore.read_state(ask_dir) or {}
    except (OSError, ValueError):
        return {}


def _directory(store: AskStore) -> bool:
    """Rows stored whole (a directory, a list of emails, a written answer's emails): finished once built."""
    return is_static(store, store.plan())


def _no_ai(store: AskStore) -> bool:
    """Built with no AI at all (a directory, a list of emails)."""
    plan = store.plan()
    return (plan is not None and plan.route in ("directory", "mails")) or store.get("kind") in STATIC_KINDS


def _progress(store: AskStore) -> dict:
    """Conversations matched (within the cap), read, not read and not readable, counted from the store."""
    ranked = store.ranked()
    units = store.units()
    by_conv: dict[str, list[str]] = {}
    for u in units:
        by_conv.setdefault(u.conv, []).append(u.status)
    total = sum(1 for r in ranked if r.status != "over_cap")
    read = sum(1 for r in ranked if r.status == "unit" and by_conv.get(r.conv)
               and all(s in ("read", "failed") for s in by_conv[r.conv]))
    failed = sum(1 for r in ranked if r.status == "unit" and "failed" in by_conv.get(r.conv, []))
    over = sum(1 for r in ranked if r.status == "over_cap")
    return {"total": total, "read": read, "failed": failed, "over_cap": over, "unread": total - read}


def is_partial(store: AskStore) -> bool:
    """True while the ask is unfinished or anything matched is still unread."""
    if _directory(store):
        state = _state(store).get("state")
        return state not in (None, "done")
    state = _state(store).get("state")
    p = _progress(store)
    return state not in DONE_STATES or p["unread"] > 0 or p["over_cap"] > 0


def file_name(store: AskStore, fmt: str, *, tz_offset_min: int = 0) -> str:
    """ask-YYYYMMDD-HHMM[-partial].xlsx|csv|pdf|docx, in the browser's local time."""
    ext = fmt if fmt in ("csv", "pdf", "docx") else "xlsx"
    stamp = _now_local(tz_offset_min).strftime("%Y%m%d-%H%M")
    return f"ask-{stamp}{'-partial' if is_partial(store) else ''}.{ext}"


# ---------------------------------------------------------------------------------------------------------------

def _visible(columns: list[dict]) -> list[dict]:
    return [c for c in columns if not c.get("hidden")]


def _answer_value(col: dict, cell: dict | None):
    """A typed date for a full ISO date field, blank for a missing date, "Not stated" for other missing text."""
    if not cell or cell.get("flag") in ("missing", "pending"):
        return None if col["field"] in table.DATE_FIELDS else NOT_STATED
    if col["field"] in table.DATE_FIELDS and cell.get("flag") != "edited":
        iso = table._iso(str(cell.get("norm") or ""))
        if iso:
            return date.fromisoformat(iso)
    if col["field"] == "emails_exchanged" and isinstance(cell.get("norm"), int) and str(cell.get("v")).isdigit():
        return cell["norm"]
    return str(cell.get("v") if cell.get("v") is not None else "")


def _short(d: str, tz: int = 0) -> str:
    """The day of an email date, in the ask's time zone (the day its Event date cell shows)."""
    return textutil.email_day(d, tz) or (d or "")[:10]


def _ask_tz(store: AskStore) -> int:
    return textutil.tz_minutes(store.get("tz_min"))


# What the screen marks on a cell, in words, so a file read after the session is gone says the same.
FLAG_NOTES = {"from_other": "from another email about this candidate", "changed": "changed between emails",
              "from_email": "the date the email was sent (the email states no date)",
              "start_date": "the start date (the email states no date for this event)",
              "edited": "edited by you", "included": "included by you"}
# Flags that say where a value comes from, also written next to its source in the Sources sheet.
SOURCE_NOTES = ("from_other", "changed", "from_email", "start_date")


def _row_notes(row: dict, vis: list[dict]) -> str:
    notes = []
    for c in vis:
        note = FLAG_NOTES.get(((row["cells"].get(c["key"]) or {}).get("flag")) or "")
        if note:
            notes.append(f"{c['label']}: {note}")
    return "; ".join(notes)


def _has_notes(rows: list[dict], vis: list[dict]) -> bool:
    return any(_row_notes(r, vis) for r in rows)


def _row_sources(store: AskStore, row: dict, cols: list[dict]) -> str:
    """'E-mail dates · subjects' of a row's sources, at most 3, separated by ' ; '."""
    src: list[dict] = []
    for c in cols:
        for s in (row["cells"].get(c["key"]) or {}).get("src", []):
            if s not in src:
                src.append(s)
    seen: list[str] = []
    for s in table.sources(store, src, limit=None):
        if not s.get("item_id"):
            continue
        label = f"{_short(s['date'], _ask_tz(store))} · {s['subject']}".strip(" ·")
        if label and label not in seen:
            seen.append(label)
        if len(seen) == 3:
            break
    return " ; ".join(seen)


def _answer_sheet(store: AskStore, rows: list[dict], cols: list[dict]) -> list[list]:
    vis = _visible(cols)
    notes = _has_notes(rows, vis)
    out = [[c["label"] for c in vis] + (["Notes"] if notes else []) + ["Sources", "Row ID"]]
    for r in rows:
        out.append([_answer_value(c, r["cells"].get(c["key"])) for c in vis] + ([_row_notes(r, vis)] if notes else [])
                   + [_row_sources(store, r, cols), r["id"]])
    return out


def _sources_sheet(store: AskStore, rows: list[dict], cols: list[dict]) -> list[list]:
    out = [list(SOURCE_HEADER)]
    tz = _ask_tz(store)
    vis = _visible(cols)
    for r in rows:
        for c in vis:
            cell = r["cells"].get(c["key"])
            if not cell or cell.get("flag") in ("missing", "pending"):
                continue
            note = FLAG_NOTES.get(cell.get("flag") or "") if cell.get("flag") in SOURCE_NOTES else None
            for s in table.sources(store, cell.get("src", []), limit=None):
                value = s["value"] or str(cell.get("v") or "")
                check = f"{s['check']}; {note}" if note else s["check"]
                out.append([r["id"], c["label"], value, s["quote"], check, _short(s["date"], tz), s["sender"],
                            s["recipients"], s["subject"], s["folder"], s["attachment"]])
            also = [{"fact_id": x} for x in cell.get("also", []) if isinstance(x, int)]
            for s in table.sources(store, also, limit=None):
                out.append([r["id"], c["label"], s["value"], s["quote"], table.CHECK_LABELS["also"],
                            _short(s["date"], tz), s["sender"], s["recipients"], s["subject"], s["folder"],
                            s["attachment"]])
    return out


def _about(row: dict, cols: list[dict]) -> str:
    for field in ("candidate_name", "person", "job_title", "company"):
        col = next((c for c in cols if c["field"] == field), None)
        cell = row["cells"].get(col["key"]) if col else None
        if cell and cell.get("flag") not in ("missing", "pending"):
            return str(cell.get("v") or "")
    return f"Row {row['id']}"


def _review_sheet(store: AskStore, v: int, outside: list[dict], cols: list[dict]) -> tuple[list[list], set[int]]:
    out = [list(REVIEW_HEADER)]
    bold: set[int] = set()
    review = table.materialize(store, v, "review", limit=ALL)["rows"]
    if review:
        bold.add(len(out))
        out.append(["Needs review", None, None, None, None, None, None])
        facts = [{"fact_id": e["src"][0]["fact_id"]} for e in review if e.get("src")]
        by_fact = {s["fact_id"]: s for s in table.sources(store, facts, limit=None)}
        tz = _ask_tz(store)
        for e in review:
            s = by_fact.get(e["src"][0]["fact_id"]) if e.get("src") else None
            out.append([e["about"], table.field_label(e["field"]) if e["field"] else "", e["value"], e["why"],
                        s["quote"] if s else "", _short(s["date"], tz) if s else "", s["subject"] if s else ""])
    if outside:
        bold.add(len(out))
        out.append(["Outside your filter", None, None, None, None, None, None])
        for r in outside:
            out.append([_about(r, cols), None, None, f"Outside your filter: {r.get('reason') or ''}".strip(),
                        None, None, None])
    unread = table.unread_rows(store)
    if unread:
        bold.add(len(out))
        out.append(["Not read yet", None, None, None, None, None, None])
        for u in unread:
            out.append([u.get("title") or "", None, None, f"Not read yet: {u.get('title') or ''} ({u['reason']})",
                        None, _short(u.get("first_date") or ""), None])
    return out, bold


def _status(store: AskStore) -> str:
    if _directory(store):
        plan = store.plan()
        route = plan.route if plan is not None else store.get("kind")
        st = _state(store)
        if is_partial(store):                 # downloaded before it was finished: never called complete
            state = st.get("state")
            if state == "failed":
                why = "stopped by an error"
            elif state == "paused":
                why = _paused_why(st)
            elif state == "partial":
                label = str(st.get("label") or "")
                m = re.match(r"Read [\d,]+ of [\d,]+ matching conversations?\. (.+)", label, re.S)
                why = (m.group(1).strip() if m else label).rstrip(".") or "stopped"
                why = why[:1].lower() + why[1:]
            else:
                why = "still being worked on"
            return f"Not finished: {why}"
        if route == "answer":
            label = str(st.get("label") or "").strip()
            return f"Complete: {label.rstrip('.')}" if label else "Complete"
        return "Complete: built from the whole mailbox" if route == "directory" else \
            "Complete: built from the emails' headers"
    p = _progress(store)
    st = _state(store)
    if not is_partial(store):
        if not int(p["total"] or 0):
            # nothing was left to read: say why, as the panel does ("7 emails mention Python, but none was ...")
            label = str(st.get("label") or "").strip()
            return f"Complete: {label}" if label else "Complete: no matching conversation was left to read"
        return f"Complete: {askjob.read_all(p['total'])} read"
    state = st.get("state")
    why = ""
    if state == "partial":
        label = str(st.get("label") or "")
        # "Read {read} of {total} matching conversation(s). {why}" (askjob / sessions); keep only the why.
        m = re.match(r"Read [\d,]+ of [\d,]+ matching conversations?\. (.+)", label, re.S)
        why = m.group(1).strip() if m else label
    elif state == "paused":
        why = _paused_why(st)
    elif state == "failed":
        why = "stopped by an error"
    elif state in ("queued_index", "queued", "planning", "searching", "reading"):
        why = "still reading"
    if not why and p["over_cap"]:
        why = (f"{askjob.count(p['over_cap'], 'more matched conversation')} "
               f"{'is' if int(p['over_cap']) == 1 else 'are'} beyond the limit")
    if not why and p["failed"]:
        why = f"{p['failed']} could not be read"
    return (f"Partial: {int(p['read'] or 0):,} of {askjob.count(p['total'], 'matching conversation')} read "
            f"({why or 'not finished'})")


def _paused_why(st: dict) -> str:
    """Why a paused ask waits, in the panel's words (askjob.pause stores why and, for the day's limit, cause)."""
    if st.get("why") == "busy":
        return "paused: the AI service is busy"
    return {"cap": "paused: this site's daily limit on AI use is reached",
            "service": "paused: the AI service's daily limit is used up for now"}.get(
        str(st.get("cause") or ""), "paused: the free AI allowance is used up for now")


def _plan_words(st: dict) -> str:
    """", paid plan" / ", free plan" as the ask last knew it; nothing when it never asked the AI service."""
    plan = st.get("plan")
    return f", {plan} plan" if plan in ("free", "paid") else ""


def _how_sheet(store: AskStore, v: int, counts: dict, *, tz_offset_min: int) -> list[list]:
    out: list[list] = [["Item", "Detail"], ["Status", _status(store)]]
    out.append(["Question", str(store.get("request") or "")])
    directory = _no_ai(store)
    if directory:
        out.append(["How", DIRECTORY_NOTE])
    answer = store.get("answer") or {}
    if answer.get("text"):
        out.append(["Answer", "\n".join([str(answer["text"]), *(f"- {p.get('text')}" for p in answer.get("parts") or []
                                                                 if isinstance(p, dict))])])
    understood = store.get("understood") or []
    if understood:
        out.append(["What I understood", "\n".join(f"{c.get('k')}: {c.get('v')}" for c in understood
                                                  if isinstance(c, dict))])
    plan = store.plan()
    if plan is not None and plan.assumptions:
        out.append(["Assumptions", "\n".join(str(a) for a in plan.assumptions)])
    stages = store.stages()
    if stages:
        out.append(["Searched", "\n".join(f"{s.get('label') or s.get('name')}: {s.get('count')}" for s in stages)])
    piles = store.piles()
    if piles:
        out.append(["Set aside", "\n".join(f"{p.get('label') or p.get('name')}: {p.get('count')}" for p in piles)])
    if not _directory(store):
        p = _progress(store)
        out.append(["Conversations", f"read {p['read']} · not read {p['unread']} · could not be read {p['failed']}"
                    + (f" · beyond the limit {p['over_cap']}" if p["over_cap"] else "")])
    out.append(["Rows", f"answer {counts['answer']} · review {counts['review']} · outside {counts['outside']}"])
    if plan is not None and plan.route == "person":
        summary = store.get("summary") or []
        if summary:
            out.append(["Summary", "\n".join(str(s.get("text")) for s in summary if isinstance(s, dict))])
        timeline = store.get("timeline") or []
        out.append(["Timeline", askjob.count(len(timeline), "email")])
    if not directory:
        usage = store.usage_totals() or {}
        tokens = usage.get("tokens")
        if tokens is None:
            tokens = sum(int(usage.get(k) or 0) for k in ("prompt", "completion"))
        out.append(["AI service", f"Groq, model {_model()}{_plan_words(_state(store))}"])
        out.append(["Rounds", str(store.get("round") or 1)])
        out.append(["AI requests used", str(usage.get("requests") or 0)])
        out.append(["Tokens used", str(tokens or 0)])
    cols = table.columns(store, 1)
    lines = []
    for ver in store.chain(v):
        ops = ver.get("ops") or []
        line = f"{ver.get('v')} - {ver.get('label') or ''}"
        if ops:
            line += f" ({table.describe(ops, cols)})"
        lines.append(line)
    out.append(["Versions", "\n".join(lines)])
    out.append(["Made at", _now_local(tz_offset_min).isoformat(timespec="seconds")])
    out.append(["Prompt version", getattr(prompts, "PROMPT_VERSION", "")])
    out.append(["Note", NOTE if not directory else DIRECTORY_NOTE])
    return out


def _model() -> str:
    try:
        from . import config
        return str(getattr(config, "GROQ_MODEL", "") or "openai/gpt-oss-120b")
    except ImportError:
        return "openai/gpt-oss-120b"


def _widths(cols: list[dict]) -> list[int]:
    out = []
    for c in _visible(cols):
        f = c["field"]
        out.append(14 if f in table.DATE_FIELDS else 40 if f in ("technology", "candidate_email", "emails", "note",
                                                                   "hires_for", "skills") else 22)
    return out + [40, 10]


def build_xlsx(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    """The workbook: Answer, Sources, Needs review, How this was made."""
    answer = table.materialize(store, v, "answer", limit=ALL)
    outside = table.materialize(store, v, "outside", limit=ALL)["rows"]
    cols = answer["columns"]
    rows = answer["rows"]
    review, bold = _review_sheet(store, v, outside, cols)
    counts = table.counts(store, v)
    sheets = [("Answer", _answer_sheet(store, rows, cols)), ("Sources", _sources_sheet(store, rows, cols)),
              ("Needs review", review), ("How this was made", _how_sheet(store, v, counts, tz_offset_min=tz_offset_min))]
    answer_widths = _widths(cols)
    if _has_notes(rows, _visible(cols)):
        answer_widths = answer_widths[:len(_visible(cols))] + [40] + answer_widths[len(_visible(cols)):]
    widths = {"Answer": answer_widths, "Sources": [8, 18, 24, 80, 22, 12, 30, 30, 40, 24, 24],
              "Needs review": [28, 16, 24, 50, 80, 12, 40], "How this was made": [22, 100]}
    return xlsx.workbook(sheets, widths=widths, freeze_header=True, bold_rows={"Needs review": bold})


def build_csv(store: AskStore, v: int, tab: str = "answer") -> bytes:
    """One tab of version v as CSV (UTF-8 with BOM, CRLF). The Answer tab has the Answer sheet's columns."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    if tab in ("answer", "outside"):
        page = table.materialize(store, v, tab, limit=ALL)
        cols = page["columns"]
        vis = _visible(cols)
        notes = _has_notes(page["rows"], vis)
        header = [c["label"] for c in vis] + (["Notes"] if notes else []) + ["Sources", "Row ID"] + \
            (["Why outside"] if tab == "outside" else [])
        w.writerow([csv_cell(x) for x in header])
        for r in page["rows"]:
            values = []
            for c in vis:
                value = _answer_value(c, r["cells"].get(c["key"]))
                values.append("" if value is None else value.isoformat() if isinstance(value, date) else value)
            values += ([_row_notes(r, vis)] if notes else []) + [_row_sources(store, r, cols), r["id"]] + \
                ([r.get("reason") or ""] if tab == "outside" else [])
            w.writerow([csv_cell(x) for x in values])
    elif tab == "review":
        w.writerow([csv_cell(x) for x in ("About", "Field", "Value", "Why")])
        for e in table.materialize(store, v, "review", limit=ALL)["rows"]:
            w.writerow([csv_cell(x) for x in (e["about"], table.field_label(e["field"]) if e["field"] else "",
                                              e["value"], e["why"])])
    else:
        w.writerow([csv_cell(x) for x in ("Title", "First date", "Last date", "Why")])
        for u in table.unread_rows(store):
            w.writerow([csv_cell(x) for x in (u.get("title"), u.get("first_date"), u.get("last_date"), u["reason"])])
    return ("﻿" + buf.getvalue()).encode("utf-8")


# --------------------------------------------------------------------------------------------- PDF and Word

_ISO_DAY = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
MAX_DOC_ROWS = 5_000         # rows a PDF or Word file holds; Excel and CSV hold them all


def _day_text(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _days_in(text: str) -> str:
    """ISO days in a sentence written for people ("from 2023-10-02") as "Oct 2, 2023"."""
    def one(m):
        try:
            return _day_text(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            return m.group(0)
    return _ISO_DAY.sub(one, text or "")


def _document(store: AskStore, v: int, *, tz_offset_min: int = 0) -> dict:
    """What a PDF or Word file of the answer holds: the question as its title, a line of status, the written
    answer (or the person summary) and the table's visible columns."""
    title = str(store.get("shown") or store.get("request") or "Answer").strip()
    made = _now_local(tz_offset_min)
    meta = [f"{_status(store)} · made {_day_text(made.date())} at {made:%H:%M}"]
    understood = [f"{c.get('k')}: {c.get('v')}" for c in store.get("understood") or [] if isinstance(c, dict)]
    if understood:
        meta.append("What I understood: " + "; ".join(understood))
    paragraphs: list[str] = []
    answer = store.get("answer") or {}
    tz = _ask_tz(store)
    if answer.get("text"):
        paragraphs.append(_days_in(str(answer["text"])))
        for part in answer.get("parts") or []:
            if not isinstance(part, dict) or not part.get("text"):
                continue
            where = []
            for src in table.sources(store, part.get("src") or [], limit=None)[:3]:
                if src.get("item_id"):
                    day = _days_in(_short(src.get("date") or "", tz))
                    where.append(f"{day} · {src.get('subject') or ''}".strip(" ·"))
            paragraphs.append("• " + _days_in(str(part["text"])) + (f" (from: {'; '.join(where)})" if where else ""))
    plan = store.plan()
    if plan is not None and plan.route == "person":
        paragraphs += [_days_in(str(x.get("text"))) for x in store.get("summary") or [] if isinstance(x, dict)]
    page = table.materialize(store, v, "answer", limit=MAX_DOC_ROWS)
    vis = _visible(page["columns"])
    rows = []
    for r in page["rows"]:
        line = []
        for c in vis:
            value = _answer_value(c, r["cells"].get(c["key"]))
            line.append("" if value is None else _day_text(value) if isinstance(value, date) else str(value))
        rows.append(line)
    total = int(page.get("total") or len(rows))
    changes = [str(ver.get("label") or "").rstrip(".") for ver in store.chain(v) if int(ver.get("v") or 1) > 1]
    changes = [c for c in changes if c]
    if changes:
        # the answer's sentence counts what was found first; the table is the list as changed in the chat
        meta.append(f"Changed after it was found: {_days_in('; '.join(changes))}. {total:,} row"
                    f"{'s' if total != 1 else ''} now.")
    if total > len(rows):
        meta.append(f"The first {len(rows):,} of {total:,} rows are shown; Excel and CSV hold every row.")
    elif not rows and not paragraphs and is_partial(store):
        paragraphs.append("The answer was not finished when this file was made. Download it again once it is.")
    elif not rows and not paragraphs:
        paragraphs.append(_days_in(str(store.get("empty_label") or "Nothing in the emails matched.")))
    return {"title": title, "meta": meta, "columns": [c["label"] for c in vis] if rows else [], "rows": rows,
            "paragraphs": paragraphs}


def build_pdf(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    return pdfdoc.build(**_document(store, v, tz_offset_min=tz_offset_min))


def build_docx(store: AskStore, v: int, *, tz_offset_min: int = 0) -> bytes:
    return docxdoc.build(**_document(store, v, tz_offset_min=tz_offset_min))
