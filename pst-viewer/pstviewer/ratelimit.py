"""Keeping Ask inside the AI service's limits: a per-minute token window and a rolling 24-hour ledger.

The ledger is a small JSON file next to the work folder that lists, per model, the time and token count of each
AI request in the last 24 hours. It holds counts only, never text. Groq's daily limits refill continuously, so
nothing here waits for a daily reset: the ask resumes when old requests age out of the 24-hour window, or when
Groq's own "try again in" time says so.

Every count is prompt - cached + completion: cached prompt tokens do not count toward Groq's limits.

The limits themselves come from Groq's answers when it states them (x-ratelimit-limit-tokens is the per-minute
limit, x-ratelimit-limit-requests the daily request limit) and from the settings until it has: a paid plan then
needs no settings. Groq states no daily token limit; the free plan's (a setting) is kept only while the stated
limits are the free plan's, since the paid plan has none. A limit the site's owner set (PSTV_GROQ_*) is a cap:
the stated one is used when lower, never more than the owner allowed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from .aitypes import ChatResult, QuotaExhausted, RateHeaders, RateLimited, RequestTooLarge

log = logging.getLogger("pstviewer.ask")

try:
    import fcntl
except ImportError:          # Windows
    fcntl = None             # type: ignore[assignment]
try:
    import msvcrt
except ImportError:          # everything but Windows
    msvcrt = None            # type: ignore[assignment]

DAY = 24 * 3600.0
MINUTE = 60.0
MINUTE_SHARE = 0.9          # use at most this share of the per-minute tokens
DAY_SHARE = 0.97            # soft daily limit: this share of the daily tokens
PROBE_SECONDS = 600.0       # when the ledger says the day is used up, let one request through this often
HEADER_GRACE = 30.0         # added to Groq's request reset time
UNKNOWN_WAIT = 600.0        # a daily limit with no stated wait
NOMINAL_REQUEST = 4000      # a typical request, for the allowance shown in the panel
FREE_TPM = 8000             # Groq's free plan (gpt-oss): tokens a minute
FREE_RPD = 1000             # and requests a day
PAID_FACTOR = 2             # limits more than this many times the free plan's mean a paid plan
LIMITS_MAX_AGE = 7 * DAY    # limits Groq stated longer ago than this are not trusted
LIMITS_REFRESH = 3600.0     # how often unchanged stated limits are written again (to keep them fresh)

CPT_DEFAULT = 3.2           # characters per token, before any calibration
CPT_MIN, CPT_MAX = 2.5, 4.5
CPT_ALPHA = 0.2


@contextmanager
def _locked(lock_path: Path) -> Iterator[None]:
    """An exclusive lock between processes (fcntl, or msvcrt on Windows; none elsewhere)."""
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        elif msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


LEDGER_VERSION = 3
BUCKET = 60.0               # requests are counted per minute: one [t, requests, tokens] per model and minute
# The per-minute window every process shares (several ask children may run at once, each with calls sent ahead):
# [t, tokens, request id, kind] per request of the last minute. A request about to be sent is counted at once
# (SENT, with its estimate) and its real count replaces it when it is answered; one that must wait for room takes
# its place in the line at once (WAITING, at the time it may go as far as is known), so later requests queue behind it, never
# ahead. When it may go is worked out again each time it asks: an estimate is mostly far above the real count (text the service
# has in its cache is free of the limit), and three questions at once waited minutes for room that was there.
FINAL, SENT, WAITING = 0, 1, 2
MINUTE_KEEP = 1000          # most requests kept in that window (far more than one minute ever holds)


def holder_key(name: str) -> str:
    """How one ask's requests are named in the ledger ("holders"): a hash of its folder's name, never the name."""
    return "h:" + hashlib.sha256(str(name).encode()).hexdigest()[:24]


def _minute_list(entry: dict, now: float) -> list[list]:
    """The model's shared per-minute window as it is at `now` (older requests dropped; a damaged item too)."""
    raw = entry.get("minute")
    keep = []
    for x in raw if isinstance(raw, list) else []:
        if (isinstance(x, list) and len(x) == 4 and _finite(x[0]) and _finite(x[1]) and isinstance(x[2], str)
                and x[3] in (FINAL, SENT, WAITING) and x[0] > now - MINUTE):
            keep.append(x)
    keep = keep[-MINUTE_KEEP:]
    entry["minute"] = keep
    return keep


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _slot(window: list[list], est: int, start: float, budget: float) -> float:
    """The earliest time from `start` (no earlier than every request in the window) at which a request of `est`
    tokens fits the minute's budget, or the window is empty."""
    times = sorted({start} | {x[0] + MINUTE for x in window if x[0] + MINUTE > start})
    for t in times:
        used = sum(x[1] for x in window if x[0] > t - MINUTE)
        if used <= 0 or used + est <= budget:
            return t
    return times[-1]


class Ledger:
    """Per-model counts of the AI requests of the last 24 hours, shared by every process through one file.

    File: {"v": 3, "spent": {"requests": n, "tokens": n}, "models": {model: {"entries": [[t, requests, tokens],
    ...], "cpt": 3.2, "probe_at": t|null, "limits": {"tpm": n|null, "rpd": n|null, "at": t}}},
    "users": {key: [[t, requests, tokens], ...]}, "holders": {key: [requests, tokens, t]}}; each model may also keep
    "minute": [[t, tokens, request id, kind], ...], the per-minute window every process shares (reserve).
    "limits" are the ones Groq last stated, when it has. Entries are per-minute buckets: t is the time of the
    bucket's latest request (so a bucket ages out no earlier than its last request). "spent" only ever grows: the
    server reads how much one ask's child spent from it. "users" holds the same buckets per browser and network
    address (hashed keys, never a cookie or an address), for each one's share of the day (charge, used).
    An older file (v2: one entry per request) is migrated, never reset: a version change keeps the day's counts."""

    def __init__(self, path: Path, model: str):
        self.path = Path(path)
        self.model = model
        self._lock_path = self.path.with_name(self.path.name + ".lock")

    # ---- file access
    def _parse(self) -> dict:
        try:
            return _migrate(json.loads(self.path.read_text(encoding="utf-8")))
        except Exception:                # unreadable, or JSON with values no ledger holds: start again empty
            return _migrate(None)

    def _read(self) -> dict:
        """The file as it is now, parsed at most once per change of the file (shared by every Ledger of this
        process: the panel's status poll makes a new one each time). Read only: _update parses its own copy."""
        try:
            st = os.stat(self.path)
            sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            sig = None
        key = str(self.path)
        hit = _CACHE.get(key)
        if sig is not None and hit is not None and hit[0] == sig:
            return hit[1]
        data = self._parse()
        if sig is not None:
            if len(_CACHE) > 16:
                _CACHE.clear()
            _CACHE[key] = (sig, data)
        return data

    def _model(self, data: dict) -> dict:
        entry = data["models"].get(self.model)
        if not isinstance(entry, dict):
            entry = data["models"][self.model] = {}
        if not isinstance(entry.get("entries"), list):
            entry["entries"] = []
        entry.setdefault("cpt", CPT_DEFAULT)
        entry.setdefault("probe_at", None)
        return entry

    def _peek(self) -> dict:
        """The model's entry for reading (the cached parse is never changed)."""
        entry = self._read()["models"].get(self.model)
        return entry if isinstance(entry, dict) else {}

    def _write(self, data: dict) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, self.path)

    @contextmanager
    def _update_all(self) -> Iterator[dict]:
        """Read, change and write the whole file under the lock. Old entries are dropped on every write."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _locked(self._lock_path):
            data = self._parse()
            yield data
            _prune(data)
            self._write(data)

    @contextmanager
    def _update(self) -> Iterator[dict]:
        """Read, change and write the model's entry under the lock."""
        with self._update_all() as data:
            yield self._model(data)

    def _entries(self, since: float) -> list[list]:
        entries = self._peek().get("entries")
        entries = entries if isinstance(entries, list) else []
        return sorted((e for e in entries if _entry_ok(e) and e[0] > since), key=lambda e: e[0])

    # ---- public
    def record(self, *, prompt: int, cached: int, completion: int, requests: int = 1, t: float | None = None,
               holder: str = "", rid: str = "") -> None:
        """Counts one answered request. `holder`: the ask it was for (holder_key), so the server can tell what
        each of several asks running at once spent. `rid`: the request's place in the shared minute window,
        which its real count replaces."""
        tokens = max(0, int(prompt) - int(cached)) + max(0, int(completion))
        when = time.time() if t is None else float(t)
        with self._update_all() as data:
            model = self._model(data)
            _add(model["entries"], when, int(requests), tokens)
            spent = data["spent"]
            spent["requests"] = int(spent.get("requests") or 0) + int(requests)
            spent["tokens"] = int(spent.get("tokens") or 0) + tokens
            if holder:
                held = data["holders"].get(holder)
                held = held if isinstance(held, list) and len(held) == 3 and all(map(_finite, held)) else [0, 0, 0]
                data["holders"][holder] = [int(held[0]) + int(requests), int(held[1]) + tokens, round(when, 3)]
            window = _minute_list(model, when)
            if rid:
                window[:] = [x for x in window if not (x[2] == rid and x[3] == SENT)]
            window.append([round(when, 3), tokens, "", FINAL])

    def spent(self) -> tuple[int, int]:
        """(requests, tokens) counted since the file began, by every model. Only ever grows."""
        spent = self._read().get("spent") or {}
        return int(spent.get("requests") or 0), int(spent.get("tokens") or 0)

    def spent_by(self, holder: str) -> tuple[int, int]:
        """(requests, tokens) counted for one ask (record's holder) in the last 24 hours. Only grows meanwhile."""
        held = (self._read().get("holders") or {}).get(holder)
        if not isinstance(held, list) or len(held) != 3 or not all(map(_finite, held)):
            return 0, 0
        return max(0, int(held[0])), max(0, int(held[1]))

    def reserve(self, rid: str, est: int, now: float, budget: float) -> float:
        """The per-minute limit, shared by every process: seconds request `rid` must wait before it is sent, 0 when
        it may go now (it is then counted at once, with its estimate). A request that must wait is put in line at
        the time it may go, behind every request already waiting, so a large one is never passed for ever by small
        ones; asked again, it keeps its place, and its time is worked out anew from what the others really used."""
        with self._update() as entry:
            window = _minute_list(entry, now)
            # an earlier try of this request that got no answer counted (a busy service): not counted any more
            window[:] = [x for x in window if not (x[2] == rid and x[3] == SENT)]
            mine = next((x for x in window if x[2] == rid), None)
            if mine is None:
                mine = [now, 0, rid, WAITING]
                window.append(mine)
            mine[1] = max(0, int(est))
            used = [x for x in window if x[3] != WAITING]
            at = max([now] + [x[0] for x in used])
            for x in (x for x in window if x[3] == WAITING):        # those before this one in the line go first
                at = _slot(used, x[1], at, budget)
                used.append([at, x[1], x[2], SENT])
                if x is mine:
                    break
            mine[0] = round(at, 3)
            if at <= now:
                mine[3] = SENT
                return 0.0
            return at - now

    def forget_process(self, pid: int) -> None:
        """A child that ended without giving up its places in the minute window (it was killed): a request it was
        waiting to send is dropped; one it had sent still counts, as the service may have counted it."""
        prefix = f"{int(pid)}."
        with self._update_all() as data:
            for model in data["models"].values():
                raw = model.get("minute") if isinstance(model, dict) else None
                if not isinstance(raw, list):
                    continue
                keep = []
                for x in raw:
                    if isinstance(x, list) and len(x) == 4 and isinstance(x[2], str) and x[2].startswith(prefix):
                        if x[3] == WAITING:
                            continue
                        x = [x[0], x[1], "", FINAL]
                    keep.append(x)
                model["minute"] = keep

    def release(self, rid: str) -> None:
        """Request `rid` will not be sent after all, or got no answer: its place in the minute window is given up."""
        with self._update() as entry:
            raw = entry.get("minute")
            if isinstance(raw, list):
                entry["minute"] = [x for x in raw if not (isinstance(x, list) and len(x) == 4 and x[2] == rid
                                                          and x[3] in (SENT, WAITING))]

    def charge(self, keys: list[str], *, requests: int, tokens: int, t: float) -> None:
        """Counts what one ask spent against its browser's and its network address's share of the day."""
        if not keys or (requests <= 0 and tokens <= 0):
            return
        with self._update_all() as data:
            users = data["users"]
            for key in keys:
                buckets = users.get(key)
                if not isinstance(buckets, list):
                    buckets = users[key] = []
                _add(buckets, float(t), max(0, int(requests)), max(0, int(tokens)))

    def used(self, key: str, now: float) -> list[list]:
        """The buckets [t, requests, tokens] charged to one key in the last 24 hours, oldest first."""
        buckets = self._read()["users"].get(key)
        if not isinstance(buckets, list):
            return []
        return sorted((e for e in buckets if _entry_ok(e) and e[0] > now - DAY), key=lambda e: e[0])

    def window(self, now: float) -> dict:
        entries = self._entries(now - DAY)
        return {"requests": sum(e[1] for e in entries), "tokens": sum(e[2] for e in entries)}

    def recent(self, now: float, seconds: float = MINUTE) -> list[tuple[float, int]]:
        """(time, tokens) of the requests of the last `seconds`, oldest first."""
        return [(float(e[0]), int(e[2])) for e in self._entries(now - seconds)]

    def age_out_at(self, now: float, *, need_tokens: int, tpd: int | None, rpd: int) -> float:
        """The earliest time at which the 24-hour window has room for one more request of need_tokens.
        tpd None: no daily token limit (a paid plan)."""
        entries = self._entries(now - DAY)
        token_room = math.inf if tpd is None else DAY_SHARE * tpd
        need = min(max(0, need_tokens), token_room) if tpd is not None else 0
        requests = sum(e[1] for e in entries)
        tokens = sum(e[2] for e in entries)
        at = now
        for t, n, tok in entries:
            if requests < rpd - 1 and tokens + need <= token_room:
                break
            requests -= n
            tokens -= tok
            at = t + DAY + 1.0
        return max(now, at)

    def chars_per_token(self) -> float:
        try:
            cpt = float(self._peek().get("cpt") or CPT_DEFAULT)
        except (TypeError, ValueError):
            cpt = CPT_DEFAULT
        return min(CPT_MAX, max(CPT_MIN, cpt))

    def calibrate(self, chars: int, prompt_tokens: int) -> None:
        if chars <= 0 or prompt_tokens <= 0:
            return
        sample = min(CPT_MAX, max(CPT_MIN, chars / prompt_tokens))
        with self._update() as entry:
            try:
                old = float(entry.get("cpt") or CPT_DEFAULT)
            except (TypeError, ValueError):
                old = CPT_DEFAULT
            entry["cpt"] = round(min(CPT_MAX, max(CPT_MIN, (1 - CPT_ALPHA) * old + CPT_ALPHA * sample)), 4)

    def stated_limits(self, now: float) -> dict | None:
        """{"tpm", "rpd", "at"} as Groq last stated them for this model (either may be None), or None when it
        never has, or not in the last LIMITS_MAX_AGE."""
        value = self._peek().get("limits")
        if not isinstance(value, dict):
            return None
        at = value.get("at")
        if not isinstance(at, (int, float)) or not math.isfinite(at) or now - at > LIMITS_MAX_AGE:
            return None
        out = {"tpm": _positive(value.get("tpm")), "rpd": _positive(value.get("rpd")), "at": float(at)}
        return out if out["tpm"] is not None or out["rpd"] is not None else None

    def state_limits(self, *, tpm: int | None, rpd: int | None, t: float) -> None:
        """Keeps the limits Groq stated (a value it left out keeps the one known before)."""
        with self._update() as entry:
            old = entry.get("limits") if isinstance(entry.get("limits"), dict) else {}
            entry["limits"] = {"tpm": _positive(tpm) or _positive(old.get("tpm")),
                               "rpd": _positive(rpd) or _positive(old.get("rpd")), "at": round(float(t), 3)}

    def probe_at(self) -> float | None:
        value = self._peek().get("probe_at")
        return float(value) if isinstance(value, (int, float)) else None

    def set_probe(self, t: float) -> None:
        with self._update() as entry:
            entry["probe_at"] = float(t)


def _positive(value) -> int | None:
    """A positive whole number, or None (absent, unreadable, zero or negative)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value) if value >= 1 else None


def _entry_ok(e) -> bool:
    return (isinstance(e, list) and len(e) == 3
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in e))


_CACHE: dict[str, tuple[tuple, dict]] = {}     # ledger path -> (file signature, parsed file)


def _add(buckets: list, t: float, requests: int, tokens: int) -> None:
    """Adds one request's counts to the bucket of its minute (the last one, when t is in its minute)."""
    t = round(float(t), 3)
    last = buckets[-1] if buckets and _entry_ok(buckets[-1]) else None
    if last is not None and math.floor(last[0] / BUCKET) == math.floor(t / BUCKET):
        last[0] = max(last[0], t)
        last[1] = int(last[1]) + requests
        last[2] = int(last[2]) + tokens
    else:
        buckets.append([t, requests, tokens])


def _aggregate(entries: list) -> list[list]:
    """Entries (one per request, or buckets already) merged into per-minute buckets, oldest first."""
    out: list[list] = []
    for e in sorted((e for e in entries if _entry_ok(e)), key=lambda e: e[0]):
        _add(out, e[0], int(e[1]), int(e[2]))
    return out


def _migrate(data) -> dict:
    """Any earlier ledger as the current one. A v2 file (one entry per request, no "users" or "spent") keeps its
    counts, merged into per-minute buckets; only an unreadable file starts again empty."""
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        return {"v": LEDGER_VERSION, "spent": {"requests": 0, "tokens": 0}, "models": {}, "users": {}, "holders": {}}
    if data.get("v") != LEDGER_VERSION:
        for m in data["models"].values():
            if isinstance(m, dict) and isinstance(m.get("entries"), list):
                m["entries"] = _aggregate(m["entries"])
        data["v"] = LEDGER_VERSION
    if not isinstance(data.get("users"), dict):
        data["users"] = {}
    if not isinstance(data.get("holders"), dict):
        data["holders"] = {}
    spent = data.get("spent") if isinstance(data.get("spent"), dict) else {}
    data["spent"] = {k: _whole(spent.get(k)) for k in ("requests", "tokens")}
    return data


def _whole(value) -> int:
    """A count read from the file: a finite, non-negative whole number, else 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return max(0, int(value))


def _prune(data: dict) -> None:
    """Drop entries more than 24 hours older than the newest one. Measured from the newest entry rather than
    the wall clock, so a test's fake clock and the real one both work."""
    models = [m for m in data["models"].values() if isinstance(m, dict) and isinstance(m.get("entries"), list)]
    for m in models:
        m["entries"] = [e for e in m["entries"] if _entry_ok(e)]
    users = data.get("users") if isinstance(data.get("users"), dict) else {}
    for key in list(users):
        if isinstance(users[key], list):
            users[key] = [e for e in users[key] if _entry_ok(e)]
        else:
            del users[key]
    newest = max([e[0] for m in models for e in m["entries"]] + [e[0] for b in users.values() for e in b],
                 default=None)
    if newest is not None:
        for m in models:
            m["entries"] = [e for e in m["entries"] if e[0] > newest - DAY]
        for key in list(users):
            users[key] = [e for e in users[key] if e[0] > newest - DAY]
            if not users[key]:
                del users[key]
    holders = data.get("holders") if isinstance(data.get("holders"), dict) else {}
    for key in list(holders):
        h = holders[key]
        if not (isinstance(h, list) and len(h) == 3 and all(map(_finite, h))) or \
                (newest is not None and h[2] <= newest - DAY):
            del holders[key]


def _quietly(fn: Callable, *args, **kwargs) -> None:
    """Ledger writes never stop an ask: the ledger is a soft limit, and Groq's own 429 still protects."""
    try:
        fn(*args, **kwargs)
    except (OSError, ValueError, TypeError, OverflowError) as e:
        log.warning("ai ledger write failed (%s)", type(e).__name__)


class Limiter:
    """Decides, before each AI request, whether to send it now, wait a little, or pause the ask.

    before() returns seconds to wait (the per-minute limit) or raises QuotaExhausted (the day's allowance) or
    RequestTooLarge. after() records what a request cost. `sleep` is what llm.call waits with, so tests can
    pass a fake clock and a fake sleep together."""

    def __init__(self, ledger: Ledger, *, tpm: int, rpd: int, tpd: int, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, probe_per_task: bool = False,
                 owner_set: frozenset[str] | set[str] | tuple = (), holder: str = ""):
        self.ledger = ledger
        self.holder = str(holder or "")         # the ask these requests are for (Ledger.record's holder)
        self._held: set[str] = set()            # requests of this limiter with a place in the shared minute window
        # The settings: used until Groq states its limits, and kept as caps when the site's owner set them
        # (owner_set names them: "tpm", "rpd", "tpd").
        self._settings = {"tpm": int(tpm), "rpd": int(rpd), "tpd": int(tpd)}
        self.owner_set = frozenset(owner_set)
        self._stated: dict | None = None        # {"tpm", "rpd", "at"} as Groq last stated them
        self.tpm, self.rpd = int(tpm), int(rpd)
        self.tpd: int | None = int(tpd)         # None: no daily token limit (a paid plan)
        self.paid = False
        self.clock = clock
        self.sleep = sleep
        self._headers: RateHeaders | None = None
        # The day's probe was given to the request in flight: its retries (a busy service, a stray error) go on
        # under it instead of pausing the ask for PROBE_SECONDS before the service ever answered.
        self._holds_probe = False
        # With probe_per_task the probe lasts for the caller's whole task (askjob calls release_probe when it
        # ends), so the task's own resends (a cut-off answer, a bad one) go under it too: the task ends in one
        # probe instead of pausing PROBE_SECONDS before each resend.
        self.probe_per_task = bool(probe_per_task)
        # Requests of the last minute by an earlier round still count at the service.
        self._minute: deque[tuple[float, int]] = deque(ledger.recent(clock()))
        try:
            self._stated = ledger.stated_limits(clock())
        except OSError:
            self._stated = None
        self._apply()

    # ---- the limits in force
    def _apply(self) -> None:
        """Sets tpm, rpd, tpd and paid from the settings and what Groq stated."""
        stated = self._stated or {}

        def pick(name: str) -> int:
            setting, said = self._settings[name], stated.get(name)
            if said is None:
                return setting
            return min(setting, said) if name in self.owner_set else said

        def plan_basis(name: str) -> int | None:
            """What tells the plan: Groq's stated limit (before the owner's cap), else one the owner set. A
            setting the owner did not set is the free plan's default (or a test's), never a sign of a paid plan."""
            if stated.get(name) is not None:
                return stated[name]
            return self._settings[name] if name in self.owner_set else None

        self.tpm, self.rpd = pick("tpm"), pick("rpd")
        # Paid only when every known limit is above the free plan's: some free models state one high limit
        # (llama-4-scout 30,000 tokens a minute, llama-3.1-8b 14,400 requests a day) but never both.
        known = [(v, free) for v, free in ((plan_basis("tpm"), FREE_TPM), (plan_basis("rpd"), FREE_RPD))
                 if v is not None]
        self.paid = bool(known) and all(v > PAID_FACTOR * free for v, free in known)
        if "tpd" in self.owner_set or not self.paid:
            self.tpd = self._settings["tpd"]
        else:
            self.tpd = None
        # A daily limit the site's owner set that is in force: the token one, or a request one below Groq's.
        said_rpd = stated.get("rpd")
        self._owner_daily = self.paid and (
            "tpd" in self.owner_set
            or ("rpd" in self.owner_set and (said_rpd is None or self._settings["rpd"] < said_rpd)))

    def _learn(self, h: RateHeaders, now: float) -> None:
        """Groq stated its limits in an answer: use them from now on, and keep them for the next process."""
        tpm, rpd = _positive(h.limit_tokens), _positive(h.limit_requests)
        if tpm is None and rpd is None:
            return
        old = self._stated or {}
        tpm, rpd = tpm or old.get("tpm"), rpd or old.get("rpd")
        if (tpm, rpd) != (old.get("tpm"), old.get("rpd")) or now - float(old.get("at") or 0) >= LIMITS_REFRESH:
            _quietly(self.ledger.state_limits, tpm=tpm, rpd=rpd, t=now)
            self._stated = {"tpm": tpm, "rpd": rpd, "at": now}
        self._apply()

    def plan(self) -> str:
        """"paid" when Groq's stated limits (or the owner's) are above the free plan's, else "free"."""
        return "paid" if self.paid else "free"

    @property
    def daily_cap(self) -> bool:
        """A paid plan with a daily limit the site's owner set (tokens, or requests below Groq's): Groq states
        no daily token limit on paid, so only such a limit can stop an ask for the day."""
        return bool(getattr(self, "_owner_daily", False))

    # ---- checks before a request
    def before(self, est_tokens: int) -> float:
        now = self.clock()
        if est_tokens > self.tpm:
            raise RequestTooLarge("This request is larger than the AI service allows in one minute.")
        self._check_headers(now)
        probe = self._check_day(now, est_tokens)
        wait = self._minute_wait(now, est_tokens)
        if probe and wait == 0 and not self._holds_probe:
            # The ledger says the day is used up, but let this one through: Groq's own answer is what counts.
            _quietly(self.ledger.set_probe, now)
            self._holds_probe = True
        return wait

    def request_over(self) -> None:
        """The request holding the day's probe is over (answered or given up): the next one waits its turn,
        unless the probe lasts for the whole task (probe_per_task). A place it still holds in the shared minute
        window (it was stopped while waiting, or got no answer) is given up."""
        self._probe_over()
        rid = self._rid()
        if rid in self._held:
            self._held.discard(rid)
            _quietly(self.ledger.release, rid)

    def _probe_over(self) -> None:
        if not self.probe_per_task:
            self._holds_probe = False

    def _rid(self) -> str:
        """The request this thread is sending through this limiter (llm.call sends one at a time per thread)."""
        return f"{os.getpid()}.{id(self)}.{threading.get_ident()}"

    def release_probe(self) -> None:
        """The task holding the day's probe is over: the next one waits its turn."""
        self._holds_probe = False

    def _check_headers(self, now: float) -> None:
        h = self._headers
        if h is None or h.remaining_requests is None or h.remaining_requests > 1:
            return
        resume_at = h.at + (h.reset_requests_s if h.reset_requests_s is not None else UNKNOWN_WAIT) + HEADER_GRACE
        if resume_at > now:
            raise QuotaExhausted(resume_at=resume_at, source="headers")

    def _check_day(self, now: float, est: int) -> bool:
        """The rolling 24-hour soft limit. True when this request may go only as the probe of the last
        PROBE_SECONDS; raises QuotaExhausted when that probe was already used."""
        used = self.ledger.window(now)
        tokens_ok = self.tpd is None or used["tokens"] + est <= DAY_SHARE * self.tpd
        if used["requests"] < self.rpd - 1 and tokens_ok:
            return False
        probe = self.ledger.probe_at()
        if probe is None or now - probe >= PROBE_SECONDS or self._holds_probe:
            return True
        resume_at = min(self.ledger.age_out_at(now, need_tokens=est, tpd=self.tpd, rpd=self.rpd),
                        probe + PROBE_SECONDS)
        raise QuotaExhausted(resume_at=max(resume_at, now + 1.0), source="ledger")

    def _minute_wait(self, now: float, est: int) -> float:
        """Seconds to wait for the per-minute limit; 0 when the request goes now (and is then counted at once).
        The window is the ledger's, shared by every process that sends requests with this key: several asks
        running at once wait their turn in it rather than together going over the limit (and failing)."""
        while self._minute and self._minute[0][0] <= now - MINUTE:
            self._minute.popleft()
        budget = MINUTE_SHARE * self.tpm
        h = self._headers
        if (h is not None and h.at > now - MINUTE and h.remaining_tokens is not None
                and h.remaining_tokens < est):
            reset = min(MINUTE, h.reset_tokens_s if h.reset_tokens_s is not None else MINUTE)
            if h.at + reset - now > 0:
                return h.at + reset - now
        rid = self._rid()
        try:
            wait = self.ledger.reserve(rid, est, now, budget)
        except (OSError, ValueError, TypeError, OverflowError) as e:
            # the ledger cannot be written: this process's own window, as a soft limit (Groq's 429 still protects)
            log.warning("ai minute window not shared (%s)", type(e).__name__)
            return self._own_minute_wait(now, est, budget)
        self._held.add(rid)
        return max(0.0, wait)

    def _own_minute_wait(self, now: float, est: int, budget: float) -> float:
        wait = 0.0
        used = sum(tok for _, tok in self._minute)
        if self._minute and used + est > budget:
            to_free = used + est - budget
            freed = 0
            for t, tok in self._minute:
                freed += tok
                wait = t + MINUTE - now
                if freed >= to_free:
                    break
        return max(0.0, wait)

    # ---- bookkeeping after a request
    def after(self, result: ChatResult, *, chars: int = 0) -> None:
        """A request answered: count its tokens (minute window and ledger), keep its rate headers, and
        calibrate the characters-per-token estimate when `chars` (the request's text length) is given."""
        now = self.clock()
        self._probe_over()
        if result.headers is not None and result.headers.present():
            self._headers = result.headers
            self._learn(result.headers, now)
        u = result.usage
        self._count(now, prompt=u.prompt, cached=u.cached, completion=u.completion)
        if chars > 0 and u.prompt > 0:
            _quietly(self.ledger.calibrate, chars, u.prompt)

    def spent(self, *, prompt: int = 0, cached: int = 0, completion: int = 0) -> None:
        """A request that cost tokens but gave no usable answer (cut off, or output the service rejected)."""
        self._count(self.clock(), prompt=prompt, cached=cached, completion=completion)

    def _count(self, now: float, *, prompt: int, cached: int, completion: int) -> None:
        tokens = max(0, prompt - cached) + max(0, completion)
        self._minute.append((now, tokens))
        rid = self._rid()
        _quietly(self.ledger.record, prompt=prompt, cached=cached, completion=completion, t=now, holder=self.holder,
                 rid=rid if rid in self._held else "")
        self._held.discard(rid)

    def on_rate_limited(self, err: RateLimited) -> float:
        """Seconds to wait for a per-minute limit; raises QuotaExhausted for a daily one."""
        now = self.clock()
        if err.headers is not None and err.headers.present():
            self._headers = err.headers
            self._learn(err.headers, now)
        retry = err.retry_s
        if retry is None and err.headers is not None:
            retry = err.headers.retry_after_s
        if err.day_signal or (retry is not None and retry > 120):
            raise QuotaExhausted(resume_at=now + (retry if retry is not None else UNKNOWN_WAIT), source="groq")
        if retry is None:
            h = err.headers
            retry = min(MINUTE, h.reset_tokens_s) if h is not None and h.reset_tokens_s is not None else 10.0
        return retry + 1.0

    def allowance(self) -> dict:
        """{"requests_left", "tokens_left", "resume_at", "plan", "daily_cap", "tokens_per_day", "requests_per_day",
        "frees_at"} for the panel; resume_at is None
        unless paused, tokens_left None when there is no daily token limit (a paid plan without the owner's cap)."""
        now = self.clock()
        used = self.ledger.window(now)
        requests_left = max(0, self.rpd - used["requests"])
        tokens_left = None if self.tpd is None else max(0, int(self.tpd - used["tokens"]))
        h = self._headers
        if h is not None and h.remaining_requests is not None and h.at > now - DAY:
            requests_left = min(requests_left, h.remaining_requests)
        resume_at = None
        try:
            self._check_headers(now)
            tokens_over = self.tpd is not None and used["tokens"] + NOMINAL_REQUEST > DAY_SHARE * self.tpd
            if used["requests"] >= self.rpd - 1 or tokens_over:
                resume_at = self.ledger.age_out_at(now, need_tokens=NOMINAL_REQUEST, tpd=self.tpd, rpd=self.rpd)
        except QuotaExhausted as e:
            resume_at = e.resume_at
        # the day's totals and when the oldest use in the 24-hour window ages out, for the chat's usage bar
        try:
            oldest = self.ledger._entries(now - DAY)
            frees_at = float(oldest[0][0]) + DAY if oldest else None
        except Exception:
            frees_at = None
        return {"requests_left": requests_left, "tokens_left": tokens_left, "resume_at": resume_at,
                "plan": self.plan(), "daily_cap": self.daily_cap,
                "tokens_per_day": None if self.tpd is None else int(self.tpd),
                "requests_per_day": int(self.rpd) if self.rpd and self.rpd != float("inf") else None,
                "frees_at": frees_at}
