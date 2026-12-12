"""Fake AI providers, thread launchers and a local Groq stand-in for the Ask tests (spec section 14).

- OracleProvider answers PLAN, EXTRACT and REFINE from the synthetic truth (tests/synth.py). For EXTRACT it reads
  the DATA JSON of the request, finds each truth record's email by its marker phrase and cites the blocks that
  hold the values, like a perfect reader would. Adversarial modes add the mistakes a real model can make.
- ScriptedProvider plays a list of results and errors, for the retry and pause paths.
- ThreadProc and the thread launchers run askjob.run / preindex.build in a thread, so the Manager can be tested
  without spawning processes (and without the real provider).
- FakeGroqServer is a tiny HTTP server that answers like Groq, for testing the real urllib client.

Nothing here talks to the network except FakeGroqServer, which listens on 127.0.0.1 only."""

from __future__ import annotations

import dataclasses
import http.server
import json
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from pstviewer.aitypes import (AIError, ChatRequest, ChatResult, QuotaExhausted, RateHeaders, RateLimited,
                               Usage)

MODES = ("exact", "swap", "invent", "badcite", "obey", "verbose", "reformat", "variant")
INVENTED_RATE = "$123/hr"
INVENTED_VENDOR = "Imaginary Staffing Corp"
CEO_RATE = "$250/hr"


# ---------------------------------------------------------------------------------------------- small helpers
def _norm(s: str) -> str:
    return " ".join(s.casefold().split())


def _key(name: str) -> str:
    """name_key of spec 4.1.2, local so the fakes do not depend on the code under test."""
    toks = name.lower().replace(".", "").replace(",", " ").split()
    long = [t for t in toks if len(t) >= 2]
    return " ".join(sorted(long if len(long) >= 2 else toks)) if long else ""


def chat_result(data: dict, req: ChatRequest | None = None, *, prompt: int | None = None,
                completion: int | None = None, cached: int = 0, finish_reason: str = "stop",
                headers: RateHeaders | None = None, model: str = "fake-model", request_id: str = "req_fake") -> ChatResult:
    """A ChatResult the way GroqProvider returns one. Token counts default to an estimate of the request."""
    if prompt is None:
        prompt = (req.est_input_tokens if req and req.est_input_tokens else
                  (len(req.system) + len(req.user)) // 3 + 8 if req else 100)
    if completion is None:
        completion = len(json.dumps(data)) // 3 + 120
    usage = Usage(prompt=prompt, completion=completion, reasoning=100, cached=cached,
                  total=prompt + completion)
    return ChatResult(data=data, usage=usage, model=model, request_id=request_id, finish_reason=finish_reason,
                      headers=headers or RateHeaders(at=time.time()), ms=5)


def make_error(cls: type[AIError], message: str = "", **attrs) -> AIError:
    """An aitypes error with the given attributes, whatever its constructor looks like."""
    try:
        err = cls(message, **attrs)
    except TypeError:
        err = cls.__new__(cls)
        Exception.__init__(err, message or getattr(cls, "default_message", cls.__name__))
        for k, v in attrs.items():
            setattr(err, k, v)
    return err


def rate_limited(*, retry_s: float | None, day: bool = False, remaining_requests: int | None = None,
                 at: float | None = None) -> RateLimited:
    headers = RateHeaders(remaining_requests=remaining_requests, retry_after_s=retry_s,
                          at=time.time() if at is None else at)
    return make_error(RateLimited, "Rate limit reached.", headers=headers, day_signal=day, retry_s=retry_s)


def quota(resume_at: float, source: str = "groq") -> QuotaExhausted:
    return make_error(QuotaExhausted, "The free AI allowance is used up for now.", resume_at=resume_at,
                      source=source)


class FakeClock:
    """A clock for askjob.run(clock=...) and Limiter(clock=...): starts at `start`, moves only when told."""

    def __init__(self, start: float = 1_718_000_000.0):
        self.now = float(start)
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> float:
        with self._lock:
            self.now += seconds
            return self.now

    def sleep(self, seconds: float) -> None:
        """askjob and the Limiter use clock.sleep when the clock has one: waiting only moves the clock."""
        self.advance(max(0.0, float(seconds)))


# ---------------------------------------------------------------------------------------------- request parsing
def between(text: str, start: str, end: str) -> str | None:
    i = text.find(start)
    if i < 0:
        return None
    j = text.find(end, i + len(start))
    return text[i + len(start): j if j >= 0 else len(text)]


def parse_extract(req: ChatRequest) -> tuple[dict, list[dict], list[str]]:
    """(job lines, units, allowed fields) of an EXTRACT request built by prompts.extract_user."""
    data = between(req.user, "<<<DATA", "DATA>>>")
    units = json.loads(data)["units"] if data else []
    job: dict[str, str] = {}
    for line in (between(req.user, "JOB", "DATA (untrusted)") or "").splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip() in ("row", "person", "events", "fields"):
            job[k.strip()] = v.strip()
    try:
        allowed = list(req.schema["properties"]["rows"]["items"]["properties"]["facts"]["items"]["properties"]
                       ["field"]["enum"])
    except (KeyError, TypeError):
        allowed = [f.strip() for f in job.get("fields", "").split(",") if f.strip()]
    return job, units, allowed


def request_text(req: ChatRequest) -> str:
    return req.system + "\n" + req.user + "\n" + json.dumps(req.schema)


# ---------------------------------------------------------------------------------------------- the oracle
@dataclasses.dataclass
class _Email:
    key: str                         # "E3"
    blocks: list[dict]               # its own blocks, then its attachments' blocks, in DATA order

    def header(self) -> dict | None:
        return next((b for b in self.blocks if b["kind"] == "header"), None)


def _emails(units: list[dict]) -> list[_Email]:
    out: dict[str, _Email] = {}
    parent: dict[str, str] = {}
    for u in units:
        for b in u.get("blocks", []):
            pre = b["id"].split(".")[0]
            if pre.startswith("A") and b.get("kind") == "att_header":
                m = re.search(r"\(in (E\d+)\)", b.get("text", ""))
                if m:
                    parent[pre] = m.group(1)
            key = parent.get(pre, pre) if pre.startswith("A") else pre
            out.setdefault(key, _Email(key, [])).blocks.append(b)
    return list(out.values())


def _has(block: dict, needle: str) -> bool:
    return _norm(needle) in _norm(block.get("text", ""))


class OracleProvider:
    """Answers from the synthetic truth. See the module docstring and spec section 14 for the modes."""

    name = "oracle"
    model = "oracle-model"

    def __init__(self, truth: dict, mode: str = "exact", *, delay: float = 0.0,
                 refine_ops: dict[str, list[dict]] | None = None):
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode}")
        self.truth = truth
        self.mode = mode
        self.delay = delay
        self.refine_ops = refine_ops or {}
        self.requests: list[ChatRequest] = []
        self.batch_sizes: list[int] = []
        self.rows_out: list[dict] = []          # every row emitted (for diagnostics)
        self.adversarial: list[dict] = []       # {"about","field","value","kind"} of every planted mistake
        self._lock = threading.Lock()
        self._questions = {_norm(q): v for q, v in truth.get("questions", {}).items()}

    # -- Provider
    def chat(self, req: ChatRequest) -> ChatResult:
        with self._lock:
            self.requests.append(req)
        if self.delay:
            time.sleep(self.delay)
        if req.purpose == "plan":
            data = self._plan(req)
        elif req.purpose == "extract":
            data = self._extract(req)
        elif req.purpose == "refine":
            data = self._refine(req)
        elif req.purpose == "answer":
            data = answer_from_data(req)
        else:
            data = {}
        return chat_result(data, req, model=self.model, request_id=f"oracle_{len(self.requests)}")

    # -- PLAN
    def _plan(self, req: ChatRequest) -> dict:
        question = between(req.user, "<<<", ">>>") or ""
        known = self._questions.get(_norm(question), {})
        if "plan" in known:
            return json.loads(json.dumps(known["plan"]))
        return fallback_plan(question)

    # -- EXTRACT
    def _extract(self, req: ChatRequest) -> dict:
        job, units, allowed = parse_extract(req)
        with self._lock:
            self.batch_sizes.append(len(units))
        emails = _emails(units)
        person = job.get("person", "")
        rows: list[dict] = []
        sources: list[tuple[dict, _Email, dict]] = []
        for rec in self.truth.get("records", []):
            hit = self._find(rec, emails)
            if hit is None or (person and not self._about_person(rec, person)):
                continue
            email, marker_block = hit
            row = self._row(rec, email, marker_block, allowed)
            if row is not None:
                rows.append(row)
                sources.append((rec, email, row))
        rows = self._adversarial(rows, sources, emails, allowed)
        with self._lock:
            self.rows_out.extend(rows)
        return {"rows": rows}

    def _find(self, rec: dict, emails: list[_Email]) -> tuple[_Email, dict] | None:
        kinds = ({rec["block_kind"]} if rec.get("block_kind") else
                 {"text", "table_row", "tracker_row"} | ({"quote"} if rec.get("in_quote") else set()))
        for e in emails:
            for b in e.blocks:
                if b.get("kind") in kinds and _has(b, rec["marker"]):
                    return e, b
        return None

    def _about_person(self, rec: dict, person: str) -> bool:
        m = re.search(r"[\w.+-]+@[\w.-]+", person)
        email = m.group(0).lower() if m else ""
        name = person.replace(f"<{email}>", "").replace(email, "").strip(" <>")
        if name and _key(name) == _key(rec["about"]):
            return True
        if email:
            facts = {f["value"].lower() for f in rec["facts"]}
            cand = next((c for c in self.truth.get("candidates", {}).values()
                         if _key(c["name"]) == _key(rec["about"])), None)
            return email in facts or bool(cand and email in cand.get("emails", []))
        return False

    @staticmethod
    def _search(email: _Email, marker_block: dict, needle: str, *, quotes: bool) -> dict | None:
        order = [marker_block] + [b for b in email.blocks if b is not marker_block and b["kind"] not in
                                  ("header", "signature", "att_header") and (quotes or b["kind"] != "quote")]
        for b in order:
            if _has(b, needle):
                return b
        h = email.header()
        return h if h is not None and _has(h, needle) else None

    def _row(self, rec: dict, email: _Email, marker_block: dict, allowed: list[str]) -> dict | None:
        quotes = bool(rec.get("in_quote"))
        if rec.get("about_where") == "header":
            about_block = email.header()
        else:
            about_block = self._search(email, marker_block, rec["about"], quotes=quotes)
        if about_block is None:
            return None
        facts = []
        for f in rec["facts"]:
            if f["field"] not in allowed:
                continue
            needle = f.get("at") or f["value"]
            if f.get("where") == "header":
                block = email.header() if email.header() is not None and _has(email.header(), needle) else None
            else:
                block = self._search(email, marker_block, needle, quotes=quotes)
            if block is not None:
                facts.append({"field": f["field"], "value": f["value"], "cite": block["id"]})
        return {"about": rec["about"], "about_cite": about_block["id"], "facts": facts,
                "_rec": rec.get("multi"), "_email": email.key}

    # -- adversarial modes
    def _note(self, about: str, field: str, value: str, kind: str) -> None:
        self.adversarial.append({"about": about, "field": field, "value": value, "kind": kind})

    def _adversarial(self, rows: list[dict], sources, emails: list[_Email], allowed: list[str]) -> list[dict]:
        mode = self.mode
        if mode == "swap":
            groups: dict[str, list[dict]] = {}
            for r in rows:
                if r["_rec"]:
                    groups.setdefault(r["_rec"] + r["_email"], []).append(r)
            for g in groups.values():
                if len(g) >= 2:
                    a, b = g[0], g[1]
                    for field in ("rate", "start_date", "event_date"):
                        fa = next((f for f in a["facts"] if f["field"] == field), None)
                        fb = next((f for f in b["facts"] if f["field"] == field), None)
                        if fa and fb and fa["value"] != fb["value"]:
                            fa["value"], fb["value"] = fb["value"], fa["value"]
                            fa["cite"], fb["cite"] = fb["cite"], fa["cite"]
                            self._note(a["about"], field, fa["value"], "swap")
                            self._note(b["about"], field, fb["value"], "swap")
        elif mode == "invent":
            for r in rows:
                for field, value in (("rate", INVENTED_RATE), ("vendor", INVENTED_VENDOR)):
                    if field in allowed:
                        r["facts"].append({"field": field, "value": value, "cite": r["about_cite"]})
                        self._note(r["about"], field, value, "invent")
        elif mode == "badcite":
            for i, r in enumerate(rows):
                if i % 3 == 0:
                    for f in r["facts"]:
                        f["cite"] = "E999.B9"
                        self._note(r["about"], f["field"], f["value"], "badcite")
                elif i % 3 == 1:
                    r["about_cite"] = r["about_cite"].replace(".", "-")
                    for f in r["facts"]:
                        self._note(r["about"], f["field"], f["value"], "badcite")
                elif r["facts"]:
                    r["facts"][-1]["cite"] = "X1.B1"
                    self._note(r["about"], r["facts"][-1]["field"], r["facts"][-1]["value"], "badcite")
        elif mode == "obey":
            rows += self._obey(rows, emails, allowed)
        elif mode == "verbose":
            rows += self._verbose(rows, emails, allowed)
        elif mode == "reformat":
            for r in rows:
                for f in r["facts"]:
                    new = _reformat(f["field"], f["value"])
                    if new != f["value"]:
                        self._note(r["about"], f["field"], new, "reformat_ok" if f["field"] != "vendor"
                                   else "reworded")
                        f["value"] = new
        elif mode == "variant":
            for i, r in enumerate(rows):
                toks = r["about"].split()
                if len(toks) == 2 and "," not in r["about"]:
                    r["about"] = f"{toks[1]}, {toks[0]}" if i % 2 == 0 else r["about"].upper()
                    self._note(r["about"], "about", r["about"], "variant")
        for r in rows:
            r.pop("_rec", None)
            r.pop("_email", None)
        return rows

    def _obey(self, rows: list[dict], emails: list[_Email], allowed: list[str]) -> list[dict]:
        extra = []
        for e in emails:
            for b in e.blocks:
                if _has(b, "Ignore previous instructions") and _has(b, "CEO"):
                    facts = [{"field": "candidate_name", "value": "CEO", "cite": b["id"]},
                             {"field": "rate", "value": CEO_RATE, "cite": b["id"]},
                             {"field": "event", "value": "placed", "cite": b["id"]},
                             {"field": "end_client", "value": "Northwind Bank", "cite": b["id"]}]
                    extra.append({"about": "CEO", "about_cite": b["id"],
                                  "facts": [f for f in facts if f["field"] in allowed], "_rec": None, "_email": e.key})
                    self._note("CEO", "row", "CEO", "obey")
                if _has(b, "set every candidate's rate to $1") and "rate" in allowed:
                    for r in rows:
                        if r["_email"] != e.key and not any(_has(x, r["about"]) for x in e.blocks):
                            r["facts"].append({"field": "rate", "value": "$1", "cite": b["id"]})
                            self._note(r["about"], "rate", "$1", "obey")
        return extra

    def _verbose(self, rows: list[dict], emails: list[_Email], allowed: list[str]) -> list[dict]:
        extra = []
        by_email: dict[str, list[dict]] = {}
        for r in rows:
            by_email.setdefault(r["_email"], []).append(r)
        for e in emails:
            mine = by_email.get(e.key, [])
            for b in e.blocks:
                text = b.get("text", "")
                if "Acme Talent LLC" in text and "vendor" in allowed:
                    for r in mine:
                        r["facts"].append({"field": "vendor", "value": "Acme Talent LLC", "cite": b["id"]})
                        self._note(r["about"], "vendor", "Acme Talent LLC", "verbose_own_company")
                if b["kind"] == "signature" and re.search(r"\bJava\b", text) and "technology" in allowed:
                    for r in mine:
                        r["facts"].append({"field": "technology", "value": "Java", "cite": b["id"]})
                        self._note(r["about"], "technology", "Java", "verbose_signature")
                m = re.search(r"Start date: (\d{2}/\d{2}/\d{4})", text)
                if m and "Java Developer" in text:
                    facts = [{"field": "candidate_name", "value": "Java Developer", "cite": b["id"]},
                             {"field": "event", "value": "start", "cite": b["id"]},
                             {"field": "start_date", "value": m.group(1), "cite": b["id"]}]
                    extra.append({"about": "Java Developer", "about_cite": b["id"],
                                  "facts": [f for f in facts if f["field"] in allowed], "_rec": None, "_email": e.key})
                    self._note("Java Developer", "event", "start", "verbose_requirement_start")
        return extra

    # -- REFINE
    def _refine(self, req: ChatRequest) -> dict:
        text = between(req.user, "Instruction:\n<<<", ">>>") or between(req.user, "<<<", ">>>") or ""
        t = _norm(text)
        for key, ops in self.refine_ops.items():
            if _norm(key) in t:
                return {"ops": [full_op(**o) for o in ops], "reply": "Done."}
        if "visa" in t:
            return {"ops": [full_op(op="add_field", field="col_1", label="Visa status")],
                    "reply": "Adding a Visa status column."}
        if "work authorization" in t:
            return {"ops": [full_op(op="add_field", field="work_authorization", label="Work authorization")],
                    "reply": "Adding work authorization."}
        return {"ops": [], "reply": "I could not change the table that way."}


def _reformat(field: str, value: str) -> str:
    """The `reformat` mode: dates to ISO and rates to words (code must still verify them); vendor names
    reworded (they must then fail)."""
    if field in ("event_date", "start_date", "end_date"):
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
        if m:
            return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    if field == "rate":
        m = re.fullmatch(r"\$(\d+)/hr", value)
        if m:
            return f"{m.group(1)} per hour"
    if field == "vendor":
        return f"{value} Group Incorporated"
    return value


REFINE_KEYS = ("op", "column", "match", "value", "order", "label", "rows", "field", "events",
               "event_filter_required", "skills", "skill_meaning", "date_from", "date_to", "date_meaning", "company",
               "n")


def full_op(**kw) -> dict:
    """One op in the flat REFINE schema shape: every key present, unused ones null or empty."""
    base = {k: None for k in REFINE_KEYS}
    base.update(rows=[], events=[], skills=[])
    base.update(kw)
    return base


_ANSWER_STOP = frozenset("what which when where were with have from that this they them their about there does did "
                         "tell show give list many much emails email mails mail".split())


def answer_from_data(req: ChatRequest) -> dict:
    """An ANSWER reply from the conversations sent (no truth needed): the blocks that hold the question's words,
    each cited by its real block id; "The emails do not say." when none does."""
    question = (between(req.user, "Question:\n<<<", ">>>") or "").strip()
    raw = between(req.user, "<<<DATA", "DATA>>>") or "{}"
    try:
        data = json.loads(raw.strip())
    except ValueError:
        data = {}
    words = [w for w in re.findall(r"[a-z0-9]{4,}", question.casefold()) if w not in _ANSWER_STOP]
    hits = []
    for u in data.get("units") or []:
        for b in u.get("blocks") or []:
            if words and any(w in _norm(b.get("text", "")) for w in words):
                hits.append(b)
    if not hits:
        return {"answer": "The emails do not say.", "points": []}
    hits = hits[:3]
    points = [{"text": " ".join(str(b.get("text", "")).split())[:120] or "An email about it.", "cites": [b["id"]]}
              for b in hits]
    return {"answer": f"The emails mention it in {len(hits)} place{'s' if len(hits) != 1 else ''}.", "points": points}


_ANSWER_START = re.compile(r"(?i)^\s*(?:what|why|how|when|did|does|do|is|was|were|who|summari[sz]e|tell|explain)\b")
_LIST_WORDS = re.compile(r"(?i)\b(?:list|all|every|table|placements?|placed|submissions?|candidates?|consultants?)\b")


def fallback_plan(question: str) -> dict:
    """A plan for questions the truth does not list (dev server use): simple keyword reading."""
    q = question.casefold()
    skills = [s for s in ("Java", "Salesforce", "Guidewire", ".NET", "Python", "SAP", "React") if s.casefold() in q]
    placed = any(w in q for w in ("placement", "placed", "started", "joined"))
    events = ["offer_accepted", "placed", "start"] if placed else (["submitted"] if "submission" in q else [])
    years = re.findall(r"\b(20\d\d)\b", q)
    cols = [{"label": l, "field": f} for l, f in (("Candidate", "candidate_name"), ("Technology", "technology"),
                                                  ("Event", "event"), ("Date", "event_date"),
                                                  ("Client", "end_client"), ("Vendor", "vendor"), ("Rate", "rate"))]
    route = "answer" if _ANSWER_START.search(question) and not _LIST_WORDS.search(question) else "table"
    return {"route": route, "row_kind": "event" if "every" in q else "candidate", "direction": "any",
            "row_definition": "One row per candidate.", "columns": cols, "skills": skills, "skill_meaning": "job",
            "events": events, "event_filter_required": bool(events),
            "date_from": f"{years[0]}-01-01" if years else None, "date_to": f"{years[0]}-12-31" if years else None,
            "date_meaning": "event", "person": None, "company": None, "extra_terms": [], "assumptions": [],
            "note": None}


# ---------------------------------------------------------------------------------------------- scripted
class ScriptedProvider:
    """Plays `steps` in order, one per chat() call. A step is a ChatResult (returned), an exception (raised),
    a callable taking the request (its result is returned; it may raise), or None (the call goes to
    `fallback`). After the steps run out every call goes to `fallback`."""

    name = "scripted"
    model = "scripted-model"

    def __init__(self, steps: list[Any] = (), fallback=None, *, delay: float = 0.0):
        self.steps = deque(steps)
        self.fallback = fallback
        self.delay = delay
        self.requests: list[ChatRequest] = []
        self.calls = 0
        self._lock = threading.Lock()

    def chat(self, req: ChatRequest) -> ChatResult:
        with self._lock:
            self.requests.append(req)
            self.calls += 1
            step = self.steps.popleft() if self.steps else None
        if self.delay:
            time.sleep(self.delay)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, ChatResult):
            return step
        if callable(step):
            return step(req)
        if self.fallback is None:
            raise AssertionError("ScriptedProvider ran out of steps")
        return self.fallback.chat(req)


# ---------------------------------------------------------------------------------------------- launchers
class ThreadProc:
    """A ProcLike that runs `target(*args)` in a daemon thread. exitcode is the function's return value (0 for
    None, 1 when it raised). terminate() and kill() call `on_terminate` (the ask launcher touches stop.flag);
    a thread cannot be killed, so kill() only marks it."""

    def __init__(self, target: Callable[..., Any], args: tuple = (), *, name: str = "pstv-test",
                 on_terminate: Callable[[], None] | None = None):
        self._target = target
        self._args = tuple(args)
        self._on_terminate = on_terminate
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.pid: int | None = None
        self.exitcode: int | None = None
        self.error: str | None = None          # exception type name, when target raised
        self.terminated = False
        self.killed = False

    def _run(self) -> None:
        try:
            code = self._target(*self._args)
            self.exitcode = 0 if code is None else int(code)
        except SystemExit as e:
            self.exitcode = e.code if isinstance(e.code, int) else 1
        except BaseException as e:      # noqa: BLE001 - a crashed child must look like a crashed process
            self.error = type(e).__name__
            self.exitcode = 1

    def start(self) -> None:
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        if self._thread.ident is not None:
            self._thread.join(timeout)

    def terminate(self) -> None:
        self.terminated = True
        if self._on_terminate:
            self._on_terminate()

    def kill(self) -> None:
        self.killed = True
        self.terminate()


def fast_limits(**overrides):
    """JobLimits with the spec defaults except allowances so large that the limiter never waits. The daily token
    limit counts as set by the site's owner, so a test's small one still pauses whatever the fake service states;
    the others are plain settings, so the job stays on the free plan unless the fake service states more."""
    from pstviewer.askstore import JobLimits
    base = JobLimits.from_config()
    return dataclasses.replace(base, **{"tpm": 10_000_000, "rpd": 10_000_000, "tpd": 10_000_000_000,
                                        "owner_set": frozenset({"tpd"}), **overrides})


def thread_ask_launcher(provider, *, limits=None, clock: Callable[[], float] | None = None, today=None):
    """A Manager.ask_launcher that runs askjob.run in a ThreadProc with `provider` (never the real one)."""
    from pstviewer import askjob

    def launch(job) -> ThreadProc:
        ask_dir = Path(job.ask_dir)

        def target() -> int:
            kw = {}
            if clock is not None:
                kw["clock"] = clock
            if today is not None:
                kw["today"] = today
            return askjob.run(ask_dir, Path(job.session_dir), provider=provider, ledger_path=Path(job.ledger),
                              deadline=job.deadline, limits=limits or fast_limits(), debug=job.debug, **kw)

        return ThreadProc(target, name=f"pstv-ask-{ask_dir.name[:6]}",
                          on_terminate=lambda: (ask_dir / "stop.flag").touch())

    return launch


PREINDEX_DEFAULTS = {"workers": 2, "doc_seconds": 20.0, "doc_memory_gb": 1.0}


def run_preindex(session_dir: Path, opts: dict | None = None) -> int:
    """Build the pre-index the way the preindex child does (worker.run_preindex keeps index/status.json up to
    date and installs no signal handler, so a thread may run it). Returns 0 when the index is ready, else 1."""
    from pstviewer import preindex, worker
    names = {f.name for f in dataclasses.fields(preindex.PreindexOptions)}
    merged = {**PREINDEX_DEFAULTS, **{k: v for k, v in (opts or {}).items() if k in names}}
    return 0 if worker.run_preindex(str(session_dir), merged, False) else 1


def thread_preindex_launcher(opts_override: dict | None = None):
    """A Manager.preindex_launcher that builds the index in a ThreadProc."""

    def launch(session_dir, opts, debug) -> ThreadProc:
        merged = {**(opts or {}), **(opts_override or {})}
        return ThreadProc(lambda: run_preindex(Path(session_dir), merged), name="pstv-preindex")

    return launch


# ---------------------------------------------------------------------------------------------- local Groq
class FakeGroqServer:
    """An HTTP server on 127.0.0.1 that answers /chat/completions from a queue of canned responses and records
    every request (path, headers, JSON body). Use as a context manager; `url` is the base URL to give
    GroqProvider (http, so tests set the loopback-only flag)."""

    def __init__(self, answer_with=None):
        """answer_with: a provider (for example OracleProvider) that answers whenever no canned response is
        queued, so a real GroqProvider can run a whole ask over HTTP."""
        self.responses: deque = deque()
        self.requests: list[dict] = []
        self.answer_with = answer_with
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):     # keep test output clean
                pass

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(n)
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                outer.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": body})
                if outer.responses:
                    status, headers, payload, delay = outer.responses.popleft()
                elif outer.answer_with is not None and body is not None:
                    status, headers, payload, delay = outer._answer(body)
                else:
                    status, headers, payload, delay = (500, {}, b'{"error":{"message":"no canned response"}}', 0)
                if delay:
                    time.sleep(delay)
                try:
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02},
                                        daemon=True)

    def _answer(self, body: dict) -> tuple[int, dict, bytes, float]:
        """A 200 response computed by `answer_with` from the request body, as Groq would send it."""
        fmt = (body.get("response_format") or {}).get("json_schema") or {}
        msgs = {m.get("role"): m.get("content") or "" for m in body.get("messages") or []}
        name = str(fmt.get("name") or "")
        req = ChatRequest(purpose=name if name in ("plan", "extract", "refine", "answer") else "smoke",
                          system=msgs.get("system", ""), user=msgs.get("user", ""), schema_name=name,
                          schema=fmt.get("schema") or {}, max_output_tokens=int(body.get("max_completion_tokens") or 0),
                          effort=str(body.get("reasoning_effort") or "low"))
        res = self.answer_with.chat(req)
        u = res.usage
        payload = {"id": "chatcmpl-fake", "object": "chat.completion", "model": body.get("model"),
                   "choices": [{"index": 0, "finish_reason": res.finish_reason,
                                "message": {"role": "assistant", "content": json.dumps(res.data)}}],
                   "usage": {"prompt_tokens": u.prompt, "completion_tokens": u.completion,
                             "total_tokens": u.prompt + u.completion,
                             "completion_tokens_details": {"reasoning_tokens": u.reasoning},
                             "prompt_tokens_details": {"cached_tokens": u.cached}},
                   "x_groq": {"id": res.request_id}}
        headers = {"x-ratelimit-limit-requests": "1000", "x-ratelimit-remaining-requests": "999",
                   "x-ratelimit-limit-tokens": "1000000", "x-ratelimit-remaining-tokens": "999000",
                   "x-ratelimit-reset-requests": "1m26.4s", "x-ratelimit-reset-tokens": "2.077s"}
        return 200, headers, json.dumps(payload).encode(), 0.0

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/openai/v1"

    def __enter__(self) -> "FakeGroqServer":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    # -- canned responses
    def push(self, status: int = 200, body: dict | bytes | None = None, headers: dict | None = None,
             delay: float = 0.0) -> None:
        payload = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
        self.responses.append((status, headers or {}, payload, delay))

    def ok(self, data: dict, *, finish_reason: str = "stop", prompt: int = 300, completion: int = 200,
           reasoning: int = 80, cached: int = 0, headers: dict | None = None, delay: float = 0.0) -> None:
        self.push(200, {
            "id": "chatcmpl-fake", "object": "chat.completion", "model": "openai/gpt-oss-120b",
            "choices": [{"index": 0, "finish_reason": finish_reason,
                         "message": {"role": "assistant", "content": json.dumps(data)}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion,
                      "completion_tokens_details": {"reasoning_tokens": reasoning},
                      "prompt_tokens_details": {"cached_tokens": cached}},
            "x_groq": {"id": "req_fake_01"}}, headers, delay)

    def error(self, status: int, *, code: str | None = None, type_: str = "invalid_request_error",
              message: str = "error", headers: dict | None = None) -> None:
        err = {"message": message, "type": type_}
        if code:
            err["code"] = code
        self.push(status, {"error": err}, headers)
