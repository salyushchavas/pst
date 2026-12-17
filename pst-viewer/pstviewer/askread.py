"""Reads units with the AI in small batches (the EXTRACT call) and stores the checked facts.

Each batch holds at most `per_call` units (3), at most one unit that talks about several candidates, and at most
`data_budget` estimated tokens of email text. Before it is sent, a batch whose expected answer (about one row per
email, at the size this ask's earlier answers had) would not fit in the answer room is split into smaller batches,
so no tokens are spent on an answer that would be cut off. A batch that is too large or whose answer is cut off
anyway is split into one task per unit; a single unit gets one more try with more room for the answer (when more
room can be had: not past the service's output cap) before it is marked as not read.
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Callable

from . import classify, cues, llm, prompts, textutil, verify
from .aitypes import (BadOutput, ChatRequest, ChatResult, OutputTruncated, Refused, RequestTooLarge)
from .askstore import AskStore, JobLimits, Plan, Task, Unit

log = logging.getLogger("pstviewer.ask")

MAX_FIELDS = 16
MAX_ROWS = 40                 # rows kept from one answer of up to CAP_UNITS units (more units, more rows)
MAX_UNVERIFIED = 50           # unchecked values kept from one such answer (never dropped silently: a note says so)
CAP_UNITS = 3                 # the free plan's batch: a paid plan's bigger batches keep the same room per unit
RETRY_OUTPUT_MAX = 4000       # room for the answer when one unit is tried again alone
MIN_OUTPUT = 600              # below this a request cannot hold a useful answer
SCHEMA_NAME = "extract"
# Expected answer size, to split a batch before it is sent rather than after its answer is cut off. Measured on
# Groq gpt-oss-120b in live asks (2026-12-11): 227-232 answer tokens per email; low-effort reasoning takes about
# 330 tokens a call (170-560) of the same output allowance.
ANSWER_PER_EMAIL = 250        # tokens per email until this ask has answers to learn from
ANSWER_SAFETY = 1.25          # the learned size is the mean so far times this
ANSWER_LEARNED = 10           # emails answered before the learned size may go below ANSWER_PER_EMAIL
REASONING_ROOM = 600          # output tokens kept for the model's reasoning


def _unit_number(unit_id: str) -> int:
    m = re.search(r"\d+", unit_id or "")
    return int(m.group(0)) if m else 0


def unit_weight(u: Unit) -> int:
    """The rows a unit is expected to give: about one per email, plus one per further candidate when the unit
    talks about several."""
    extra = max(0, len(u.cids or []) - 1) if u.multi_candidate else 0
    return max(1, len(u.item_ids or [])) + extra


def make_batches(units: list[Unit], *, data_budget: int, per_call: int, answer_room: int = 0,
                 answer_rate: float = 0.0) -> list[list[str]]:
    """Unit ids grouped for EXTRACT calls, in rank order: at most `per_call` units, at most one unit that talks
    about several candidates, at most `data_budget` estimated tokens and, when `answer_room` is given, at most
    that many expected answer tokens (unit_weight x answer_rate). A unit over a budget on its own goes alone."""
    per_call = max(1, int(per_call))
    batches: list[list[str]] = []
    current: list[str] = []
    tokens = 0
    multi = 0
    answer = 0.0
    for u in sorted(units, key=lambda u: (u.rank, _unit_number(u.unit_id), u.unit_id)):
        est = max(0, int(u.est_tokens or 0))
        m = 1 if u.multi_candidate else 0
        a = unit_weight(u) * answer_rate if answer_room > 0 and answer_rate > 0 else 0.0
        if current and (len(current) >= per_call or tokens + est > data_budget or multi + m > 1
                        or (answer_room > 0 and answer + a > answer_room)):
            batches.append(current)
            current, tokens, multi, answer = [], 0, 0, 0.0
        current.append(u.unit_id)
        tokens += est
        multi += m
        answer += a
    if current:
        batches.append(current)
    return batches


def answer_rate(store: AskStore) -> float:
    """Expected answer tokens per unit_weight: what this ask's answers took so far (times ANSWER_SAFETY), never
    below ANSWER_PER_EMAIL until ANSWER_LEARNED emails were answered."""
    seen = store.get("answer_size")
    seen = seen if isinstance(seen, dict) else {}
    try:
        tokens, weight = max(0, int(seen.get("tokens") or 0)), max(0, int(seen.get("weight") or 0))
    except (TypeError, ValueError):
        return float(ANSWER_PER_EMAIL)
    learned = tokens / weight * ANSWER_SAFETY if weight else 0.0
    return learned if weight >= ANSWER_LEARNED else max(float(ANSWER_PER_EMAIL), learned)


def _note_answer(store: AskStore, units: list[Unit], usage) -> None:
    """Counts the answer tokens (output without reasoning) of a first reading, for answer_rate. A cut-off answer
    counts too: its size is a lower bound."""
    answer = max(0, int(getattr(usage, "completion", 0) or 0) - int(getattr(usage, "reasoning", 0) or 0))
    if not answer:
        return
    seen = store.get("answer_size")
    seen = seen if isinstance(seen, dict) else {}
    store.put("answer_size", {"tokens": int(seen.get("tokens") or 0) + answer,
                              "weight": int(seen.get("weight") or 0) + sum(unit_weight(u) for u in units)})


def _anchor_field(plan: Plan) -> str:
    return "job_title" if plan.row_kind == "requirement" else "candidate_name"


def _ordered(fields: list[str]) -> list[str]:
    order = {f: i for i, f in enumerate(prompts.FIELDS)}
    return sorted(dict.fromkeys(f for f in fields if f in order), key=lambda f: order[f])


def asked_fields(plan: Plan, fields: list[str]) -> list[str]:
    """The fields the EXTRACT call asks for: all but the row's own name (the anchor field), which each row's
    `about` and `about_cite` already give; verify turns them into the anchor fact."""
    anchor = _anchor_field(plan)
    return [f for f in fields if f != anchor] or list(fields)


def fields_for(plan: Plan, task: Task) -> list[str]:
    """The fields one EXTRACT call asks for: the task's own fields (add_field), else the standard fields of the
    row kind plus the plan's column fields. Trim only optional defaults for a wide report."""
    if task.fields:
        return _ordered(list(task.fields))[:MAX_FIELDS]
    std = list(prompts.STANDARD_FIELDS.get(plan.row_kind) or prompts.STANDARD_FIELDS["candidate"])
    anchor = _anchor_field(plan)
    if anchor not in std:
        std.insert(0, anchor)
    extra = [c.get("field") for c in plan.columns or [] if isinstance(c, dict)]
    extra = [f for f in dict.fromkeys(extra)
             if f and f in prompts.FIELDS and f not in std and f not in prompts.COMPUTED_FIELDS]
    requested = [c["field"] for c in plan.columns if not c.get("hidden")
                 and c.get("field") in prompts.FIELDS and c["field"] not in prompts.COMPUTED_FIELDS]
    required = _ordered([anchor, "event", "event_date", *requested])
    optional = [f for f in std + extra if f not in required]
    return _ordered(required + optional[:max(0, MAX_FIELDS - len(required))])


def _col_labels(plan: Plan) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in plan.columns or []:
        if isinstance(c, dict) and str(c.get("field") or "").startswith("col_"):
            out[c["field"]] = str(c.get("label") or c["field"])[:60]
    return out


def job_for(plan: Plan, fields: list[str]) -> dict:
    """The JOB dict of prompts.extract_user. The plan's filters are never sent; every event is asked for."""
    labels = _col_labels(plan)
    notes = {f: prompts.FIELD_NOTES[f] for f in fields if f in prompts.FIELD_NOTES}
    cols = {}
    for f in fields:
        if f.startswith("col_"):
            cols[f] = labels.get(f) or f
            notes[f] = f'"{cols[f]}"'
    kind = plan.row_kind or "candidate"
    return {"row_kind": kind, "row": prompts.ROW_TEXT.get(kind) or prompts.ROW_TEXT["candidate"],
            "person": plan.person if kind == "person_event" else None, "fields": list(fields),
            "events": list(cues.EVENTS), "notes": notes, "col_labels": cols}


# ---------------------------------------------------------------------------------------------------------------

def _task_units(store: AskStore, task: Task) -> list[Unit]:
    wanted = list(dict.fromkeys(task.unit_ids or []))
    by_id = {u.unit_id: u for u in store.units()} if wanted else {}
    return [by_id[u] for u in wanted if u in by_id]


def _ensure_context(ctx: verify.VerifyContext, store: AskStore, units: list[Unit]) -> None:
    """Add any unit the caller's context lacks (its blocks and email dates), so verify sees the whole batch."""
    missing = [u for u in units if u.unit_id not in ctx.units]
    if not missing:
        return
    items: set[int] = set()
    for u in missing:
        ctx.units[u.unit_id] = u
        for b in store.blocks(u.unit_id):
            ctx.blocks[b.block_id] = b
            if b.item_id is not None:
                items.add(b.item_id)
        items.update(i for i in u.item_ids or [] if i is not None)
    tz = textutil.tz_minutes(store.get("tz_min"))
    for item_id, meta in store.items_meta(sorted(items - set(ctx.item_dates))).items():
        try:
            ctx.item_dates[item_id] = textutil.email_date(meta.date, tz)
        except (TypeError, ValueError):
            continue


def _unit_dict(store: AskStore, u: Unit) -> dict:
    return {"unit": u.unit_id, "title": u.title or "", "several_candidates": bool(u.multi_candidate),
            "blocks": [{"id": b.block_id, "kind": b.kind, "text": b.text or ""} for b in store.blocks(u.unit_id)]}


def _request(job: dict, fields: list[str], units: list[dict], max_output: int) -> ChatRequest:
    system = prompts.extract_system()
    user = prompts.extract_user(job, units)
    schema = prompts.extract_schema(fields)
    est = llm.estimate_tokens(system + user + json.dumps(schema, separators=(",", ":")))
    return ChatRequest(purpose="extract", system=system, user=user, schema_name=SCHEMA_NAME, schema=schema,
                       max_output_tokens=int(max_output), effort="low", est_input_tokens=est)


def _with_output(req: ChatRequest, max_output: int) -> ChatRequest:
    return ChatRequest(purpose=req.purpose, system=req.system, user=req.user, schema_name=req.schema_name,
                       schema=req.schema, max_output_tokens=int(max_output), effort="low",
                       est_input_tokens=req.est_input_tokens)


def _fields(store: AskStore, plan: Plan, task: Task) -> list[str]:
    fields = fields_for(plan, task)
    if task.fields:
        return fields
    # Fields added later with add_field are read from every unit read after that, too.
    extra = store.get("extra_fields", {}) or {}
    if isinstance(extra, dict) and extra:
        fields = _ordered(fields + [f for f in extra if f in prompts.FIELDS])
        if len(fields) > MAX_FIELDS:
            keep = set(fields_for(plan, task))
            fields = [f for f in fields if f in keep] + [f for f in fields if f not in keep]
            fields = _ordered(fields[:max(MAX_FIELDS, len(keep))])
    return fields


_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")


def our_side(owner_email: str, owner_domain: str) -> str:
    """Who "our side" is in the vendor note: the mailbox owner's domain (or address, for a personal mailbox).
    Both come from the mailbox's own metadata, never from email text, and must look like a domain or address."""
    domain = (owner_domain or "").strip().lower()
    if len(domain) <= 40 and _DOMAIN.fullmatch(domain) and not classify.is_public_domain(domain):
        return f"people at @{domain}"
    email = (owner_email or "").strip().lower()
    local, _, dom = email.partition("@")
    if len(email) <= 50 and re.fullmatch(r"[a-z0-9._%+-]{1,64}", local) and _DOMAIN.fullmatch(dom):
        return email
    return ""


def _job(store: AskStore, plan: Plan, task: Task, fields: list[str], side: str = "") -> dict:
    job = job_for(plan, fields)
    if side and "vendor" in job["notes"]:
        job["notes"]["vendor"] = prompts.vendor_note(side)
    labels = dict(store.get("extra_fields", {}) or {})
    if isinstance(task.payload, dict):
        labels.update(task.payload.get("labels") or {})
    for f in fields:
        if f.startswith("col_") and labels.get(f):
            job["col_labels"][f] = str(labels[f])[:60]
            job["notes"][f] = f'"{job["col_labels"][f]}"'
    if job["row_kind"] == "person_event":
        who = store.get("person")
        if isinstance(who, dict) and (who.get("name") or who.get("email")):
            name, email = str(who.get("name") or "").strip(), str(who.get("email") or "").strip()
            job["person"] = f"{name} <{email}>" if name and email else (name or email)
    return job


def _add_note(store: AskStore, units: list[Unit], task: Task, reason: str) -> None:
    notes = list(store.get("batch_notes", []) or [])
    about = "; ".join(u.title for u in units if u.title)[:200]
    notes.append({"task_id": task.task_id, "units": [u.unit_id for u in units], "about": about, "reason": reason})
    store.put("batch_notes", notes[-500:])


def _split(store: AskStore, task: Task, units: list[Unit], why: str, groups: list[list[str]] | None = None) -> int:
    for g in groups or [[u.unit_id] for u in units]:
        store.add_task("extract", list(g), list(task.fields or []), dict(task.payload or {}), task.priority)
    store.finish_task(task.task_id, "done", why)
    log.info("extract batch split", extra={"task": task.task_id, "units": len(units), "why": why})
    return 0


def _halves(units: list[Unit]) -> list[list[str]]:
    """A batch cut in two, in order: a failed or too large batch is tried again in halves, not one by one (each
    request repeats the instructions)."""
    ids = [u.unit_id for u in units]
    half = (len(ids) + 1) // 2
    return [g for g in (ids[:half], ids[half:]) if g]


def _give_up(store: AskStore, task: Task, units: list[Unit], code: str, note: str | None = None) -> int:
    if not task.fields:
        # Units read for an added column were read before; only a first reading can fail a unit.
        for u in units:
            store.set_unit_status(u.unit_id, "failed")
    if note:
        _add_note(store, units, task, note)
    store.finish_task(task.task_id, "failed", code)
    log.info("extract failed", extra={"task": task.task_id, "code": code})
    return 0


def max_output(limits: JobLimits, cap: int | None) -> int:
    """The answer room a request may ask for: the job's limit, within the service's learned output cap."""
    return min(limits.max_output_tokens, cap or limits.max_output_tokens)


def _single_retry(call: Callable[[ChatRequest], ChatResult], req: ChatRequest, limits: JobLimits,
                  cap: int | None) -> ChatResult | None:
    """The same unit once more with more room for the answer; None when no more room can be had (the output cap
    is not above what was just cut off) or the retry fails too."""
    most = max(RETRY_OUTPUT_MAX, req.max_output_tokens + req.max_output_tokens // 2)
    room = min(most, limits.max_request_tokens - req.est_input_tokens, cap or most)
    if room < MIN_OUTPUT or room <= req.max_output_tokens:
        return None
    try:
        return call(_with_output(req, room))
    except (BadOutput, RequestTooLarge, OutputTruncated):
        return None


def _prepare(store: AskStore, task: Task, plan: Plan, ctx: "verify.VerifyContext", limits: JobLimits,
             cap: int | None) -> tuple[list[Unit], ChatRequest | None, tuple | None]:
    """What read_batch does before it sends: (units, request, None) to send the request, or (units, None, step)
    with what to do instead: ("done", note), ("split", why, groups or None) or ("give_up", code, note)."""
    units = _task_units(store, task)
    if not units:
        return units, None, ("done", "nothing to read")
    if not task.fields and all(u.status == "read" for u in units):
        return units, None, ("done", "already read")
    _ensure_context(ctx, store, units)
    fields = asked_fields(plan, _fields(store, plan, task))
    job = _job(store, plan, task, fields, our_side(ctx.owner_email, ctx.owner_domain))
    req = _request(job, fields, [_unit_dict(store, u) for u in units], max_output(limits, cap))
    over = req.est_input_tokens + req.max_output_tokens - limits.max_request_tokens
    if over > 0:
        if len(units) > 1:
            return units, None, ("split", "too large", _halves(units))
        room = limits.max_request_tokens - req.est_input_tokens
        if room < MIN_OUTPUT:
            return units, None, ("give_up", "too_large", "this conversation is too long to read in one piece")
        req = _with_output(req, room)
    elif len(units) > 1 and not task.fields:
        # Split before sending when the answer is not expected to fit: a cut-off answer costs the whole request.
        rate, room = answer_rate(store), req.max_output_tokens - REASONING_ROOM
        if room > 0 and sum(unit_weight(u) for u in units) * rate > room:
            groups = make_batches(units, data_budget=limits.data_tokens, per_call=limits.units_per_call,
                                  answer_room=room, answer_rate=rate)
            if len(groups) > 1:         # never queue the same batch again (rounding at the edge of the room)
                return units, None, ("split", "answer too long", groups)
    return units, req, None


def ready_request(store: AskStore, task: Task, plan: Plan, ctx: "verify.VerifyContext", limits: JobLimits,
                  cap: int | None) -> ChatRequest | None:
    """The EXTRACT request read_batch would send for `task` now, or None when it would not send one as it is.
    On a paid plan askjob sends it ahead, while another call is out, and hands it back to read_batch as `ready`."""
    return _prepare(store, task, plan, ctx, limits, cap)[1]


def read_batch(store: AskStore, task: Task, plan: Plan, call: Callable[[ChatRequest], ChatResult],
               ctx: "verify.VerifyContext", round_: int, limits: JobLimits,
               output_cap: Callable[[], int | None] = lambda: None, ready: ChatRequest | None = None) -> int:
    """Run one extract task: one EXTRACT call (or a split), verify, store the facts. Returns facts stored.
    `output_cap` gives the service's learned cap on output tokens a request (None: none known). `ready` is the
    request ready_request made for this task when it was sent ahead: it is used as it is.

    The task is always finished here (done or failed) unless an error that pauses or ends the ask
    (QuotaExhausted, ProviderUnavailable, AuthFailed, TlsFailed, Stopped) is raised; then askjob puts it back,
    with the attempt counted when the service already answered (a cut-off answer too)."""
    units = _task_units(store, task) if ready is not None else []
    if units and (task.fields or any(u.status != "read" for u in units)) and \
            ready.schema == prompts.extract_schema(asked_fields(plan, _fields(store, plan, task))):
        _ensure_context(ctx, store, units)
        req, step = ready, None
    else:       # nothing sent ahead, or a column was added since: the request is made again with it
        units, req, step = _prepare(store, task, plan, ctx, limits, output_cap())
    if step is not None:
        if step[0] == "done":
            store.finish_task(task.task_id, "done", step[1])
            return 0
        if step[0] == "split":
            return _split(store, task, units, step[1], step[2])
        return _give_up(store, task, units, step[1], step[2])

    result: ChatResult | None = None
    try:
        try:
            result = call(req)
        except BadOutput:
            result = call(req)          # the same request once more: the service sometimes trips on its own JSON
    except (BadOutput, RequestTooLarge, OutputTruncated) as e:
        if isinstance(e, OutputTruncated) and not task.fields:
            _note_answer(store, units, e.usage)
        if len(units) > 1:
            return _split(store, task, units, e.code, _halves(units))
        result = _single_retry(call, req, limits, output_cap())
        if result is None:
            return _give_up(store, task, units, e.code, "the AI could not read this conversation")
    except Refused:
        if len(units) > 1:      # one conversation may be what it refused: the others are read in smaller batches
            return _split(store, task, units, "refused", _halves(units))
        return _give_up(store, task, units, "refused", "the AI service refused this request")
    if not task.fields:
        _note_answer(store, units, result.usage)
    return _store_result(store, task, units, result, ctx, round_)


def _store_result(store: AskStore, task: Task, units: list[Unit], result: ChatResult,
                  ctx: verify.VerifyContext, round_: int) -> int:
    data = result.data if isinstance(result.data, dict) else {}
    rows = data.get("rows") if isinstance(data.get("rows"), list) else []
    scale = max(1, math.ceil(len(units) / CAP_UNITS))
    max_rows, max_unverified = MAX_ROWS * scale, MAX_UNVERIFIED * scale
    if len(rows) > max_rows:
        _add_note(store, units, task, "more rows than expected in this batch")
        rows = rows[:max_rows]
    facts = verify.verify_rows({"rows": rows}, ctx, task_id=task.task_id, round_=round_)
    if task.fields:
        wanted = set(task.fields)
        facts = [f for f in facts if f.field in wanted]
    kept = []
    unverified = 0
    for f in facts:
        if f.origin == "ai" and f.verdict not in verify.VERIFIED:
            unverified += 1
            if unverified > max_unverified:
                continue
        kept.append(f)
    if unverified > max_unverified:
        extra = unverified - max_unverified
        _add_note(store, units, task, f"{extra} more unchecked value{'s' if extra != 1 else ''} in this batch "
                                      "were not kept")
    if kept:
        store.add_facts(kept)
    if not task.fields:
        for u in units:
            store.set_unit_status(u.unit_id, "read")
    store.finish_task(task.task_id, "done")
    log.info("extract batch read", extra={"task": task.task_id, "units": len(units), "rows": len(rows),
                                           "facts": len(kept)})
    return len(kept)

