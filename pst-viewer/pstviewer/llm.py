"""The AI service: the Provider seam, the Groq client (plain urllib) and the retry policy.

Only `call()` is used by the Ask pipeline. It runs in the ask child process, never in the web process.
Nothing here logs or stores email text, prompts, model output, error message bodies or the key: only the
purpose, HTTP status, error codes, token counts, durations and Groq request ids.
"""

from __future__ import annotations

import errno
import http.client
import json
import logging
import math
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import date
from typing import Protocol

from . import __version__, config
from .aitypes import *  # noqa: F401,F403  (re-exported for convenience)
from .aitypes import (AIError, AuthFailed, BadOutput, ChatRequest, ChatResult, OutputTruncated,
                      ProviderUnavailable, QuotaExhausted, RateHeaders, RateLimited, Refused, RequestTooLarge,
                      SpendLimit, Stopped, TlsFailed, UnsupportedParam, Usage)
from .ratelimit import Limiter

log = logging.getLogger("pstviewer.ask")

MAX_BODY = 2 * 1024 * 1024          # largest answer read
MAX_ERROR_BODY = 64 * 1024          # largest error answer read (in memory only, never kept)
# Seconds between tries when the service is busy or unreachable: growing short waits (each shown in the chat line),
# so an outage of a minute or so is waited out within the request, never with a long pause.
BACKOFF = (2, 10, 30, 60)
OFFLINE_TRIES = 2                   # without internet: this many more tries (a computer just woken up), then the ask pauses
BUSY_PAUSE = 60                     # then the ask pauses: this long at first (askjob.busy_pause makes it grow)
MAX_RATE_TRIES = 5                  # per-minute 429s allowed for one call
ASK_AGAIN = 2.0                     # a request waiting for the minute's room looks again this often
MAX_SLEEP = 120                     # longest single wait
EFFORTS = ("low", "medium", "high")
_SCHEMA_NAME = re.compile(r"^[a-z_]{1,40}$")
_CODE = re.compile(r"^[a-z0-9_.\-]{1,60}$")
_DAY_SIGNAL = re.compile(r"per\s+day|\bRPD\b|\bTPD\b", re.IGNORECASE)
_TRY_AGAIN = re.compile(r"try\s+again\s+in\s+((?:\d+(?:\.\d+)?(?:ms|h|m|s))+)", re.IGNORECASE)
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNIT_SECONDS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


class Provider(Protocol):
    name: str
    model: str

    def chat(self, req: ChatRequest) -> ChatResult:
        """Exactly ONE HTTP attempt; raises the aitypes errors."""
        ...


# ------------------------------------------------------------------ small parsers
def estimate_tokens(text: str, chars_per_token: float = 3.2) -> int:
    return _estimate_chars(len(text), chars_per_token)


def _estimate_chars(chars: int, chars_per_token: float) -> int:
    return math.ceil(chars / max(0.5, chars_per_token)) + 8


def block_tokens(text: str, chars_per_token: float = 3.2) -> int:
    """The tokens of one piece of a request (a block among many): its characters only, without the 8 tokens
    estimate_tokens adds once per request for its framing."""
    return math.ceil(len(text) / max(0.5, chars_per_token))


def parse_duration(value) -> float | None:
    """Seconds from "2m59.56s", "7.66s", "1h2m3s", "120ms" or a plain number; None when unreadable."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        pos, seconds = 0, 0.0
        for m in _DURATION_PART.finditer(text):
            if m.start() != pos:
                return None
            seconds += float(m.group(1)) * _UNIT_SECONDS[m.group(2)]
            pos = m.end()
        if pos != len(text):
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _int_or_none(value) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):
        return None


def parse_rate_headers(headers: Mapping[str, str] | None, at: float = 0.0) -> RateHeaders:
    """RateHeaders from the x-ratelimit-* and retry-after response headers (any letter case)."""
    h = {str(k).lower(): str(v) for k, v in (headers.items() if headers is not None else ())}
    return RateHeaders(
        limit_requests=_int_or_none(h.get("x-ratelimit-limit-requests")),
        remaining_requests=_int_or_none(h.get("x-ratelimit-remaining-requests")),
        reset_requests_s=parse_duration(h.get("x-ratelimit-reset-requests")),
        limit_tokens=_int_or_none(h.get("x-ratelimit-limit-tokens")),
        remaining_tokens=_int_or_none(h.get("x-ratelimit-remaining-tokens")),
        reset_tokens_s=parse_duration(h.get("x-ratelimit-reset-tokens")),
        retry_after_s=parse_duration(h.get("retry-after")),
        at=at,
    )


def retry_seconds(headers: RateHeaders, message: str) -> float | None:
    """The wait a 429 asks for: the number in "try again in 7m12.5s" (the more precise), else retry-after."""
    from_text = _try_again(message)
    return from_text if from_text is not None else headers.retry_after_s


def _try_again(message: str) -> float | None:
    m = _TRY_AGAIN.search(message or "")
    return parse_duration(m.group(1)) if m else None


def _usage(raw) -> Usage:
    raw = raw if isinstance(raw, dict) else {}

    def num(d, key) -> int:
        value = d.get(key) if isinstance(d, dict) else None
        return int(value) if isinstance(value, (int, float)) and value >= 0 else 0

    usage = Usage(prompt=num(raw, "prompt_tokens"), completion=num(raw, "completion_tokens"),
                  reasoning=num(raw.get("completion_tokens_details"), "reasoning_tokens"),
                  cached=num(raw.get("prompt_tokens_details"), "cached_tokens"), total=num(raw, "total_tokens"))
    if not usage.total:
        usage.total = usage.prompt + usage.completion
    return usage


def _check_request(req: ChatRequest) -> None:
    if not _SCHEMA_NAME.match(req.schema_name or ""):
        raise ValueError("schema_name must match ^[a-z_]{1,40}$")
    if req.effort not in EFFORTS:
        raise ValueError("effort must be low, medium or high")
    if req.max_output_tokens <= 0:
        raise ValueError("max_output_tokens must be positive")


def _request_chars(req: ChatRequest) -> int:
    if req.tools:
        said = sum(_turn_chars(t) for t in req.turns) if req.turns else len(req.user)
        return len(req.system) + said + len(json.dumps(list(req.tools), separators=(",", ":")))
    return len(req.system) + len(req.user) + len(json.dumps(req.schema, separators=(",", ":")))


def _turn_chars(turn: dict) -> int:
    calls = sum(len(c["function"]["name"]) + len(c["function"]["arguments"]) for c in turn.get("tool_calls") or ())
    return len(turn.get("content") or "") + len(turn.get("reasoning") or "") + calls


def _ssl_context() -> ssl.SSLContext:
    """The system's certificate store, plus certifi's when it happens to be installed (it is not a dependency)."""
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return context
    try:
        context.load_verify_locations(cafile=certifi.where())
    except (OSError, ssl.SSLError):
        pass
    return context


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is refused, never followed: the key must only ever go to the configured address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _urlopen(request: urllib.request.Request, *, timeout: float, context: ssl.SSLContext):
    """urllib.request.urlopen without redirects (urllib would resend the Authorization header to the new host)."""
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=context))
    return opener.open(request, timeout=timeout)


def _safe_code(value) -> str:
    text = str(value or "").strip().lower()
    return text if _CODE.match(text) else ""


# ------------------------------------------------------------------ the Groq client
class GroqProvider:
    """Groq's OpenAI-compatible chat completions endpoint, through urllib. One HTTP attempt per chat()."""

    name = "groq"

    def __init__(self, api_key: str, model: str, base_url: str, timeout: float):
        base_url = (base_url or "").rstrip("/")
        if not config.ai_base_url_ok(base_url):
            raise ValueError("The AI service address must start with https://.")
        if not api_key:
            raise ValueError("No key for the AI service.")
        self.__key = api_key
        self.model = model
        self.base_url = base_url
        self.timeout = float(timeout)
        # Cleared for this process if the service ever says it does not take include_reasoning (llm.call).
        self.send_include_reasoning = True
        # Cleared for this process if the service ever refuses a request sent as a conversation (ChatRequest.turns):
        # the same request goes as one text again.
        self.send_turns = True
        # Groq refuses a call whose function name is not letter for letter one it was sent (gpt-oss writes its own channel marks into the
        # name: "search<|channel|>commentary"), with a 400 after the work is done. This asks for the call as it was made: the lookup checks every
        # name and argument itself. Cleared for this process if the service ever does not take it.
        self.send_unchecked_calls = True
        # The most output tokens one request may ask for, set for this process when the service says a request
        # asked for more than the model's per-minute output allows (llm.call); None: no cap known.
        self.output_cap: int | None = None
        self._url = base_url + "/chat/completions"

    def __repr__(self) -> str:
        return f"GroqProvider(model={self.model!r})"

    __str__ = __repr__

    def body(self, req: ChatRequest) -> dict:
        """The request body: exactly these keys (no stream, reasoning_format, logprobs, n, seed, user). A request
        with functions (req.tools) gets them in place of the strict JSON schema: the reply calls one, or is text."""
        turns = [dict(t) for t in req.turns] if req.turns and self.send_turns else None
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": req.system},
                         *(turns or [{"role": "user", "content": req.user}])],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": req.schema_name, "strict": True, "schema": req.schema}},
            "temperature": 0,
            "max_completion_tokens": max_output(self, req),
            "reasoning_effort": req.effort,
        }
        if req.tools:
            del body["response_format"]
            body["tools"] = list(req.tools)
            # a step is a call; the answer may be the reply's own text. "none" when only the answer can be taken:
            # the functions are still sent (the cached prefix holds), and a call is refused by the service
            body["tool_choice"] = req.tool_choice if req.tool_choice in ("auto", "none") else "auto"
            if getattr(self, "send_unchecked_calls", False):
                body["disable_tool_validation"] = True
        if self.send_include_reasoning:
            body["include_reasoning"] = turns is not None       # asked for only where it is given back at the next step
        return body

    def chat(self, req: ChatRequest) -> ChatResult:
        _check_request(req)
        data = json.dumps(self.body(req), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(self._url, data=data, method="POST", headers={
            "Authorization": f"Bearer {self.__key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"pst-viewer/{__version__}",
        })
        started = time.monotonic()
        # `from None` everywhere: urllib's exceptions hold the response headers and body, which must not travel.
        try:
            with _urlopen(request, timeout=self.timeout, context=_ssl_context()) as resp:
                raw = resp.read(MAX_BODY + 1)
                headers = parse_rate_headers(resp.headers, time.time())
        except urllib.error.HTTPError as e:
            raise self._http_error(e) from None
        except urllib.error.URLError as e:
            # Only a certificate that cannot be verified is permanent. Other TLS trouble (an EOF or reset during
            # the handshake, an alert from a proxy) is a network blip and is retried like any other.
            if isinstance(e.reason, ssl.SSLCertVerificationError):
                raise TlsFailed() from None
            raise _unavailable(type(e.reason).__name__ if e.reason is not None else "URLError", _no_connection(e.reason)) from None
        except ssl.SSLCertVerificationError:
            raise TlsFailed() from None
        except (TimeoutError, http.client.HTTPException, OSError) as e:
            raise _unavailable(type(e).__name__, _no_connection(e)) from None
        except ValueError:
            raise Refused("The AI service address is not valid.") from None
        out = self._result(raw, headers, int((time.monotonic() - started) * 1000), tools=bool(req.tools))
        if not (req.turns and self.send_turns):
            out.reasoning = ""          # kept only where it is given back
        return out

    def _result(self, raw: bytes, headers: RateHeaders, ms: int, *, tools: bool = False) -> ChatResult:
        if len(raw) > MAX_BODY:
            raise BadOutput("The AI service's answer was too large.")
        try:
            payload = json.loads(raw)
            choice = payload["choices"][0]
            content = choice["message"].get("content")
            calls = choice["message"].get("tool_calls")
            thought = choice["message"].get("reasoning")
            finish = str(choice.get("finish_reason") or "")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise BadOutput() from None
        usage = _usage(payload.get("usage"))
        if finish == "length":
            # a reply written as text keeps what it wrote (the lookup keeps its whole lines if asking again fails)
            partial = content if tools and not calls and isinstance(content, str) else ""
            raise OutputTruncated(usage=usage, partial=partial)
        try:
            if calls:
                data = _called(calls)
            elif tools:
                # no call: the reply's text is the answer ({"content": …}); an empty reply is no answer
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("empty")
                data = {"content": content}
            else:
                data = json.loads(content)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError):
            raise BadOutput(usage=usage) from None
        if not isinstance(data, dict):
            raise BadOutput(usage=usage)
        groq = payload.get("x_groq") if isinstance(payload.get("x_groq"), dict) else {}
        request_id = str(groq.get("id") or payload.get("id") or "")[:100]
        return ChatResult(data=data, usage=usage, model=str(payload.get("model") or self.model)[:100],
                          request_id=request_id, finish_reason=finish or "stop", headers=headers, ms=ms,
                          reasoning=thought if isinstance(thought, str) else "")

    def _http_error(self, e: urllib.error.HTTPError) -> AIError:
        """Map an HTTP error to 5.5. The error message is read in memory only, to find a day signal, a
        "try again in" time or an include_reasoning complaint; it is never stored, logged or raised."""
        status = e.code
        code = etype = message = failed = named = raw_text = ""
        draft = None
        try:
            body = json.loads(e.read(MAX_ERROR_BODY) or b"{}")
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                code, etype = _safe_code(err.get("code")), _safe_code(err.get("type"))
                message = str(err.get("message") or "")
                bad = code in _BAD_OUTPUT_CODES
                draft = _draft(err.get("failed_generation"), calls=code != "json_validate_failed") if bad else None
                raw_text = str(err.get("failed_generation") or "")[:MAX_ERROR_BODY] if bad else ""
                failed = _failed_shape(err.get("failed_generation"), message) if bad else ""
                m = re.match(r'\s*\{\s*"name"\s*:\s*"([\w.]{1,60})"', str(err.get("failed_generation") or "")) if bad else None
                named = m.group(1) if m else ""
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            e.close()
        if code == "json_validate_failed" and _CUT_OFF.search(f"{message} {err.get('failed_generation') or ''}"[:2000]):
            error: AIError = OutputTruncated()   # out of room mid-answer: a smaller request helps, the same never does
        else:
            error = self._error_for(status, code, message, e.headers)
        if isinstance(error, BadOutput):
            error.draft = draft
            error.failed_shape = failed
            error.failed_name = named
            error.failed_text = raw_text        # in memory only, never logged: evals keep it for made-up mailboxes
        error.http_status = status
        error.error_code = code or etype
        return error

    def _error_for(self, status: int, code: str, message: str, raw_headers) -> AIError:
        now = time.time()
        if code == "spend_limit_reached":       # (Groq sends it with 400, as if the request were wrong)
            return SpendLimit()
        if status == 429 and _TOO_LARGE.search(message):
            # Waiting never helps a request larger than a per-minute limit: say how much output is allowed.
            m = _OUTPUT_LIMIT.search(message)
            return RequestTooLarge(output_limit=int(m.group(1)) if m else None)
        if status == 429:
            headers = parse_rate_headers(raw_headers, now)
            retry = retry_seconds(headers, message)
            day = (headers.remaining_requests == 0 or (retry is not None and retry > MAX_SLEEP)
                   or bool(_DAY_SIGNAL.search(message)))
            return RateLimited(headers=headers, day_signal=day, retry_s=retry)
        if status in (401, 403):
            return AuthFailed()
        if status == 413:
            return RequestTooLarge()
        if status == 400:
            if code in _BAD_OUTPUT_CODES:
                return BadOutput("The AI service's answer did not match the expected form.")
            if code == "context_length_exceeded":
                return RequestTooLarge()
            if self.send_include_reasoning and "include_reasoning" in message:
                return UnsupportedParam(param="include_reasoning")
            if getattr(self, "send_unchecked_calls", False) and "disable_tool_validation" in message:
                return UnsupportedParam(param="disable_tool_validation")
            if self.send_turns and _TURNS_REFUSED.search(message):
                return UnsupportedParam(param="turns")
            return Refused()
        if status == 498 or status >= 500:
            return _unavailable(f"HTTP {status}")
        if 300 <= status < 400:
            return Refused("The AI service answered with a redirect, which is not followed.")
        return Refused()


_CUT_OFF = re.compile(r"(?i)\bmax(?:imum)? completion tokens reached\b")
_TOO_LARGE = re.compile(r"(?i)\brequest too large\b")
_OUTPUT_LIMIT = re.compile(r"(?i)output tokens per minute\b[^:]*:\s*limit\s+(\d{2,7})")
# A cap below this leaves too little room for any answer: the request fails as too large instead.
MIN_OUTPUT_CAP = 512


# a 400 about the messages of a conversation (a role, a call's id, the reasoning field), never about one sent as text
_TURNS_REFUSED = re.compile(r"(?i)\breasoning\b|tool_call|messages?[.\[]\s*\d|\brole\b")


def _called(calls) -> dict:
    """The function calls of an answer as data: the first as {"step": its name, **its arguments}; any further ones
    (a model may make several in one reply), in order, under "_more" (one that cannot be read is left out)."""
    first = _call_data(calls[0])
    more = []
    for c in calls[1:8]:
        try:
            more.append(_call_data(c))
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
    return {**first, "_more": more} if more else first


def _call_data(call) -> dict:
    fn = call["function"]
    args = fn.get("arguments") or "{}"
    args = json.loads(args) if isinstance(args, str) else args
    if not isinstance(args, dict) or not isinstance(fn.get("name"), str):
        raise ValueError("not a call")
    return {**args, "step": function_name(fn["name"])}


def function_name(name: str) -> str:
    """A function's name as gpt-oss sometimes writes it ("functions.search", "search<|channel|>commentary",
    "to=functions.read"): the name itself, in lower case."""
    n = re.split(r"<\||\s", str(name or "").strip(), maxsplit=1)[0]
    return re.sub(r"^(?:to=)?(?:functions\.)?", "", n).lower()


_TO_FUNCTION = re.compile(r"\bto=(?:functions\.)?([A-Za-z_]+)[^{]{0,80}?<\|message\|>\s*(\{.*\})", re.S)
_PAREN_CALL = re.compile(r"\A\s*(?:functions\.)?([A-Za-z_]+)\s*\(\s*(\{.*\})\s*\)\s*;?\s*\Z", re.S)


def call_in_text(text) -> dict | None:
    """A function call written out as the reply's text instead of made: JSON {"name", "arguments"}, gpt-oss's own
    "to=functions.read … <|message|>{…}", or read({…}) as the whole reply. {"step": its name, **its arguments},
    else None (the caller checks the name is one of its functions)."""
    if not isinstance(text, str) or len(text) > MAX_ERROR_BODY:
        return None
    t = text.strip()
    m = _TO_FUNCTION.search(t) or _PAREN_CALL.match(t)
    if m:
        args = _json_object(m.group(2))
        return {**args, "step": function_name(m.group(1))} if args is not None else None
    data = _json_object(t) if t.startswith("{") and t.endswith("}") else None
    if data is not None and isinstance(data.get("name"), str):
        args = data.get("arguments", data.get("parameters"))
        args = _json_object(args) if isinstance(args, str) else args
        if isinstance(args, dict):
            return {**args, "step": function_name(data["name"])}
    return None


def _json_object(text) -> dict | None:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _failed_shape(raw, message: str) -> str:
    """What a refused answer looked like, by shape only (for the log; never a word of it): its length, whether
    it is JSON, and whether it looks like a function call or the model's channel markers."""
    if not isinstance(raw, str):
        return "none" + (" (message says tool)" if re.search(r"(?i)\btool\b", message or "") else "")
    kinds = []
    if re.search(r"to=functions\.|<\|call\|>|<\|channel\|>|\"name\"\s*:\s*\"(?:search|read|count|thread)", raw):
        kinds.append("call")
    t = raw.strip()
    # how a call that could not be parsed was written, by fixed words only
    kinds += [f"has-{k}" for k, x in (("to=", r"\bto\s*="), ("channel-word", r"\b(?:commentary|analysis|final)\b"), ("marks", r"<\|"),
                                      ("json-at-end", r"\{.*\}\W*\Z"), ("open-brace", r"\{[^{}]*\Z")) if re.search(x, t, re.S)]
    if t.startswith("{"):
        try:
            json.loads(t)
            kinds.append("json")
        except ValueError:
            kinds.append("json-broken" if t.rstrip().endswith("}") else "json-cut")
    elif t:
        kinds.append("text")
    return f"{len(raw)} chars " + "+".join(kinds or ["empty"])


def _draft(raw, *, calls: bool = False) -> dict | None:
    """The answer a json_validate_failed error carries (Groq's failed_generation), as a JSON object, else None.
    calls: a tool_use_failed error, whose draft may be a call written in the model's own markers."""
    if not isinstance(raw, str) or len(raw) > MAX_ERROR_BODY:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        # a call in gpt-oss's own markers ("to=functions.read … <|message|>{…}"), or one with bare quotes in its one value
        return (call_in_text(raw) or _mended_call(raw) or _call_at_end(raw)) if calls else None
    if isinstance(data, dict) and isinstance(data.get("name"), str) and isinstance(data.get("arguments"), dict):
        # a function call the service would not take (tool_choice "none", or a name it does not know)
        return {**data["arguments"], "step": function_name(data["name"])}
    return data if isinstance(data, dict) else None


_NAMED_CALL = re.compile(r"(?:\bto\s*=\s*|\bfunctions\.)(?:functions\.)?([A-Za-z_]{2,40})\b[^{}]{0,80}\Z", re.S)


def _call_at_end(raw: str) -> dict | None:
    """A reply the service could not parse (output_parse_failed) that thinks in words and then ends with one whole call, its function named
    ("… to=search commentary json {…}"): that call. None when no function is named or the JSON is not whole: a call is never guessed."""
    t = raw.rstrip().rstrip(";").rstrip()
    t = re.sub(r"(?:<\|[a-z_]{2,20}\|>\s*)+\Z", "", t).rstrip()
    if not t.endswith("}"):
        return None
    at = t.find("{")
    for _ in range(40):                     # the first brace from which the rest is one whole object
        if at < 0:
            return None
        args = _json_object(t[at:])
        if args is not None:
            m = _NAMED_CALL.search(re.sub(r"<\|[a-z_]{2,20}\|>", " ", t[:at]))
            return {**args, "step": function_name(m.group(1))} if m else None
        at = t.find("{", at + 1)
    return None


_ONE_VALUE = re.compile(r'\A\s*\{\s*"name"\s*:\s*"([\w.<>|]{1,80})"\s*,\s*"(?:arguments|parameters)"\s*:\s*\{\s*"(\w{1,40})"\s*:\s*"(.*)"\s*\}\s*\}\s*\Z', re.S)


def _mended_call(raw: str) -> dict | None:
    """A call that is broken JSON only because its one value holds quotation marks that are not escaped (a search for an "exact
    phrase"): the value as it stands between its own quotes. None for anything else: a call is never guessed."""
    m = _ONE_VALUE.match(raw)
    if m is None or re.search(r'"\s*,\s*"\w{1,40}"\s*:', m.group(3)):
        return None
    value = re.sub(r'(?<!\\)((?:\\\\)*)"', r'\1\\"', m.group(3))
    try:
        return {m.group(2): json.loads(f'"{value}"', strict=False), "step": function_name(m.group(1))}
    except ValueError:
        return None


_NO_ROUTE = frozenset(getattr(errno, name) for name in (
    "ENETUNREACH", "ENETDOWN", "EHOSTUNREACH", "EADDRNOTAVAIL", "EPERM", "EACCES",
    "WSAENETUNREACH", "WSAENETDOWN", "WSAEHOSTUNREACH", "WSAEADDRNOTAVAIL", "WSAEACCES") if hasattr(errno, name))


def _no_connection(e: object) -> bool:
    """Did the request never leave this computer: no address found for the service, no way to it, or not let out? The desktop
    app is used offline: "the AI service is busy" was said of a computer without internet."""
    return isinstance(e, socket.gaierror) or isinstance(e, OSError) and e.errno in _NO_ROUTE


def _unavailable(reason: str, offline: bool = False) -> ProviderUnavailable:
    error = ProviderUnavailable(retry_at=time.time() + BUSY_PAUSE)
    error.offline = offline
    error.reason = reason      # an exception type name or "HTTP 503": never text from the service
    return error


# ------------------------------------------------------------------ settings and the child's provider
def provider_settings() -> dict | None:
    """PARENT process only: what the ask child needs to reach the AI service, or None when Ask is off.
    The key travels to the child only inside this dict (as a spawn argument, never on a command line)."""
    if not config.ask_enabled():
        return None
    return {"provider": "groq", "key": config._GROQ_KEY, "model": config.GROQ_MODEL,
            "base_url": config.GROQ_BASE_URL, "timeout": float(config.AI_TIMEOUT_SECONDS)}


def make_provider(ai: dict) -> Provider:
    """CHILD process: the provider described by provider_settings()."""
    if (ai.get("provider") or "groq") != "groq":
        raise ValueError("Only the Groq AI service is supported.")
    return GroqProvider(ai["key"], ai["model"], ai["base_url"], float(ai.get("timeout") or 60))


# ------------------------------------------------------------------ the one entry point of the pipeline
def call(provider: Provider, limiter: Limiter, req: ChatRequest, *,
         should_stop: Callable[[], bool], on_wait: Callable[[float, str], None]) -> ChatResult:
    """Send one request within the limits, applying the retry matrix (spec 5.5).

    Waits (with on_wait(seconds, "minute_limit" | "server_busy")) for the per-minute limit and for a busy
    service; raises QuotaExhausted when the day's allowance is used up, ProviderUnavailable after the backoff,
    Stopped when should_stop() turns true while waiting, and the other aitypes errors as they come."""
    _check_request(req)
    chars = _request_chars(req)
    est_input = max(req.est_input_tokens, _estimate_chars(chars, limiter.ledger.chars_per_token()))
    try:
        return _call(provider, limiter, req, chars, est_input, should_stop, on_wait)
    finally:
        limiter.request_over()


def max_output(provider: Provider, req: ChatRequest) -> int:
    """The output tokens a request may really use: what it asks for, within the provider's learned cap."""
    return min(int(req.max_output_tokens), getattr(provider, "output_cap", None) or int(req.max_output_tokens))


def _call(provider: Provider, limiter: Limiter, req: ChatRequest, chars: int, est_input: int,
          should_stop: Callable[[], bool], on_wait: Callable[[float, str], None]) -> ChatResult:
    """llm.call's retry loop (llm.call ends the request's hold on the day's probe however this ends)."""
    rate_tries = busy_tries = auth_tries = 0
    told = 0.0                          # when the user was last told this request would go
    while True:
        est = est_input + max_output(provider, req)
        wait = limiter.before(est)
        if wait > 0:
            until = limiter.clock() + wait
            tell, told = (on_wait, until) if abs(until - told) > 5 else (_quiet, told)
            # asked again soon: the requests before it mostly use far less than was set aside for them
            _wait(limiter, wait, "minute_limit", should_stop, tell, most=ASK_AGAIN)
            continue
        started = time.monotonic()
        try:
            result = provider.chat(req)
        except UnsupportedParam as e:
            if e.param == "include_reasoning" and getattr(provider, "send_include_reasoning", False):
                provider.send_include_reasoning = False      # for this process; same attempt, sent again at once
                log.info("ai %s: include_reasoning not accepted, sending without it", _purpose(req))
                continue
            if e.param == "disable_tool_validation" and getattr(provider, "send_unchecked_calls", False):
                provider.send_unchecked_calls = False        # as include_reasoning: once a process, never a loop
                log.info("ai %s: disable_tool_validation not accepted, sending without it", _purpose(req))
                continue
            if e.param == "turns" and getattr(provider, "send_turns", False):
                provider.send_turns = False                  # the same request as one text, sent again at once
                log.info("ai %s: a conversation was not accepted, sending one text", _purpose(req))
                continue
            _log_failure(req, e)
            raise
        except RateLimited as e:
            e.headers.at = limiter.clock()
            rate_tries += 1
            _log_failure(req, e)
            delay = limiter.on_rate_limited(e)          # raises QuotaExhausted for a daily limit
            if rate_tries >= MAX_RATE_TRIES:
                raise QuotaExhausted(resume_at=limiter.clock() + max(delay, 60.0), source="groq") from None
            _wait(limiter, delay, "minute_limit", should_stop, on_wait)
            continue
        except ProviderUnavailable as e:
            _log_failure(req, e)
            if busy_tries >= (OFFLINE_TRIES if e.offline else len(BACKOFF)):
                last = ProviderUnavailable(retry_at=limiter.clock() + BUSY_PAUSE)
                last.offline = e.offline
                raise last from None
            _wait(limiter, BACKOFF[busy_tries], "offline" if e.offline else "server_busy", should_stop, on_wait)
            busy_tries += 1
            continue
        except AuthFailed as e:
            # A refused key switches Ask off for the whole site, so one stray 401/403 (a CDN or firewall hiccup)
            # must not do it: the key is refused only when the service says so twice in a row.
            _log_failure(req, e)
            auth_tries += 1
            if auth_tries >= 2:
                raise
            _wait(limiter, BACKOFF[0], "server_busy", should_stop, on_wait)
            continue
        except (OutputTruncated, BadOutput) as e:
            # The service did the work, so its tokens count, here and in every budget that sees this error; without usage, the estimate.
            u = e.usage = e.usage or Usage(prompt=est_input, completion=max_output(provider, req))
            limiter.spent(prompt=u.prompt, cached=u.cached, completion=u.completion)
            _log_failure(req, e)
            raise
        except RequestTooLarge as e:
            _log_failure(req, e)
            cap = getattr(provider, "output_cap", False)
            if e.output_limit and cap is not False and e.output_limit >= MIN_OUTPUT_CAP and \
                    (cap is None or e.output_limit < cap) and req.max_output_tokens > e.output_limit:
                # The model may write at most this much a minute: every request of this process asks for no more
                # (a long answer is then cut off and split by its caller, as any cut-off answer is).
                provider.output_cap = e.output_limit
                log.info("ai %s: output capped at %d tokens a request", _purpose(req), e.output_limit)
                continue
            raise
        except AIError as e:
            _log_failure(req, e)
            raise
        result.headers.at = limiter.clock()
        if not result.ms:
            result.ms = int((time.monotonic() - started) * 1000)
        limiter.after(result, chars=chars)
        log.info("ai %s ok: %d ms, prompt %d (cached %d), completion %d (reasoning %d), id %s",
                 _purpose(req), result.ms, result.usage.prompt, result.usage.cached, result.usage.completion,
                 result.usage.reasoning, result.request_id or "-")
        return result


def _quiet(_seconds: float, _why: str) -> None:
    """The time told still holds."""


def _wait(limiter: Limiter, seconds: float, why: str, should_stop: Callable[[], bool],
          on_wait: Callable[[float, str], None], most: float = 0.0) -> None:
    """Wait at most MAX_SLEEP seconds (or `most`, when the caller looks again before the time told), checking should_stop()
    every second.

    The wait also ends once the limiter's clock (the wall clock the limits are measured in) has passed its
    end: a computer that slept, or a clock that jumped, has already waited, and the caller asks the limiter
    again anyway."""
    seconds = min(max(0.0, float(seconds)), MAX_SLEEP)
    on_wait(seconds, why)
    seconds = min(seconds, most or seconds)
    remaining = seconds
    end = limiter.clock() + seconds
    while remaining > 0 and limiter.clock() < end:
        if should_stop():
            raise Stopped()
        step = min(1.0, remaining)
        limiter.sleep(step)
        remaining -= step
    if should_stop():
        raise Stopped()


# Groq's 400 codes for a reply the model wrote in a broken form (bad JSON, a malformed function call, output it
# could not parse): the model's fault on this try, so the request is sent again (BadOutput), never a refusal.
_BAD_OUTPUT_CODES = frozenset({"json_validate_failed", "tool_use_failed", "output_parse_failed"})


def _purpose(req: ChatRequest) -> str:
    return req.purpose if req.purpose in ("plan", "extract", "refine", "answer", "agent", "smoke") else "other"


# Expected on the free plan and handled by waiting, pausing or splitting: logged at INFO, not as warnings.
_ROUTINE = frozenset({"rate_limited", "quota", "unavailable", "truncated", "bad_output", "too_large", "stopped"})


def _log_failure(req: ChatRequest, e: AIError) -> None:
    log.log(logging.INFO if e.code in _ROUTINE else logging.WARNING, "ai %s failed: %s%s%s", _purpose(req), e.code,
            f" (HTTP {e.http_status})" if e.http_status else "", f" [{e.error_code}]" if e.error_code else "")


# ------------------------------------------------------------------ live smoke test
def smoke(provider: Provider) -> list[dict]:
    """Live test only: one tiny request with each real schema (plan, extract, refine, answer) and the lookup's
    functions (agent), so the service itself checks every shape. Returns counts and statuses only, never content."""
    return [_smoke_one(provider, req) for req in _smoke_requests()]


def _smoke_requests() -> list[ChatRequest]:
    from . import prompts      # imported here: the pipeline's llm.call does not need the prompt texts

    def req(purpose, system, user, name, schema, max_out) -> ChatRequest:
        est = estimate_tokens(system + user + json.dumps(schema, separators=(",", ":")))
        return ChatRequest(purpose=purpose, system=system, user=user, schema_name=name, schema=schema,
                           max_output_tokens=max_out, effort="low", est_input_tokens=est)

    stats = {"n_items": 220, "date_from": "2023-01-02", "date_to": "2024-06-30",
             "skills": [["Java", 40], ["Salesforce", 12]], "doc_types": [["submission", 30], ["start_confirmation", 6]]}
    fields = ["candidate_name", "candidate_email", "technology", "event", "event_date", "end_client", "rate"]
    job = {"row_kind": "candidate", "row": prompts.ROW_TEXT["candidate"], "person": None, "fields": fields,
           "events": list(prompts.EVENTS), "notes": {}, "col_labels": {}}
    unit = {"unit": "U1", "title": "RE: Submission - Nikhil Varmaan - Java", "several_candidates": False, "blocks": [
        {"id": "E1.B0", "kind": "header", "text": "2024-03-05 10:12 | From: Tomas Reyler <tomas@vendor.test> | "
                                                  "To: Recruiter <recruiter@acmetalent.test> | "
                                                  "Subject: RE: Submission - Nikhil Varmaan - Java"},
        {"id": "E1.B1", "kind": "text", "text": "Nikhil Varmaan (nikhil.varmaan@example.com) has joined Northwind "
                                                "Bank as a Java developer today, 03/05/2024. Rate $68/hr C2C."}]}
    columns = [{"key": "candidate_name", "label": "Candidate", "field": "candidate_name", "hidden": False},
               {"key": "rate", "label": "Rate", "field": "rate", "hidden": False}]
    rows = [{"id": 1, "cells": {"candidate_name": "Nikhil Varmaan", "rate": "$68/hr"}}]
    filters = {"events": ["offer_accepted", "placed", "start"], "event_filter_required": True, "skills": ["java"],
               "skill_meaning": "job", "date_from": "2024-01-01", "date_to": "2024-12-31", "date_meaning": "event",
               "company": None}
    return [
        req("plan", prompts.PLAN_SYSTEM, prompts.plan_user("Java placements in 2024 with client and rate", stats,
                                                           date(2024, 7, 1)), "plan", prompts.plan_schema(), 1500),
        req("extract", prompts.extract_system(), prompts.extract_user(job, [unit]), "extract",
            prompts.extract_schema(fields), 1200),
        req("refine", prompts.REFINE_SYSTEM, prompts.refine_user("hide the rate column", columns, rows, filters),
            "refine", prompts.refine_schema([c["key"] for c in columns]), 700),
        req("answer", prompts.ANSWER_SYSTEM, prompts.answer_user("When did Nikhil Varmaan start?", date(2024, 7, 1),
                                                                 [unit]), "answer", prompts.answer_schema(), 700),
        _smoke_agent(),
    ]


def _smoke_agent() -> ChatRequest:
    """A lookup step (askagent): the functions sent in place of a schema, the reply one call or text."""
    from . import askagent
    head = askagent.head("How many emails did Northwind send us?", date(2024, 7, 1), "recruiter@acmetalent.test",
                         {"n_items": 220, "date_from": "2023-01-02", "date_to": "2024-06-30"})
    user = head + "\nSteps left: 4. Call the next function, or answer when you can."
    fns = askagent.functions()
    return ChatRequest(purpose="agent", system=askagent.SYSTEM, user=user, schema_name="agent",
                       schema=askagent.schema(), max_output_tokens=700, effort="low", tools=fns,
                       est_input_tokens=estimate_tokens(askagent.SYSTEM + user + json.dumps(list(fns))))


def _smoke_one(provider: Provider, req: ChatRequest) -> dict:
    started = time.monotonic()
    status, error = 200, None
    usage, headers = Usage(), RateHeaders()
    for _ in range(3):
        try:
            result = provider.chat(req)
            usage, headers = result.usage, result.headers
            status, error = 200, None
            break
        except UnsupportedParam as e:
            if e.param == "include_reasoning" and getattr(provider, "send_include_reasoning", False):
                provider.send_include_reasoning = False
                continue
            status, error = getattr(e, "http_status", 0), e.code
            break
        except RateLimited as e:
            status, error, headers = 429, e.code, e.headers
            if e.day_signal or e.retry_s is None or e.retry_s > 60:
                break
            time.sleep(e.retry_s + 1)
        except AIError as e:
            status, error = getattr(e, "http_status", 0), e.code
            if isinstance(e, (OutputTruncated, BadOutput)) and e.usage is not None:
                usage = e.usage
            break
    return {"purpose": req.purpose, "status": status, "error": error,
            "ms": int((time.monotonic() - started) * 1000), "prompt": usage.prompt,
            "completion": usage.completion, "reasoning": usage.reasoning, "headers_seen": headers.present(),
            "include_reasoning": bool(getattr(provider, "send_include_reasoning", False))}
