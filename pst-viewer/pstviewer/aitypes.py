"""Requests, results and errors shared by everything that talks to the AI service.

Every error message is plain English that can be shown to staff. None of them ever holds mailbox text,
model output, HTTP headers or the key.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "ChatRequest", "Usage", "RateHeaders", "ChatResult",
    "AIError", "QuotaExhausted", "SpendLimit", "RequestTooLarge", "OutputTruncated", "BadOutput", "AuthFailed", "TlsFailed",
    "ProviderUnavailable", "Refused", "UnsupportedParam", "Stopped", "RateLimited",
]


@dataclass(frozen=True, slots=True)
class ChatRequest:
    purpose: str                # plan|extract|refine|answer|agent|smoke
    system: str
    user: str
    schema_name: str            # ^[a-z_]{1,40}$
    schema: dict                # strict JSON schema
    max_output_tokens: int
    effort: str = "low"         # low|medium|high
    est_input_tokens: int = 0   # llm.estimate_tokens(system + user + json(schema)); llm.call also checks it
    # Function specs (OpenAI form). When given, the reply is one call of one of them, returned as data
    # {"step": its name, **its arguments}, instead of JSON shaped by `schema` (askagent's steps: gpt-oss is made
    # to call functions, and left to write JSON there it sometimes tries a call and answers nothing).
    tools: tuple = ()
    # With tools: "auto" (a call or text) when empty; "none" when only an answer can be taken (the functions stay
    # in the request, so the cached prefix holds, but the reply must be text).
    tool_choice: str = ""
    # The same request as a conversation (OpenAI form, without the system message): the user's part, then each step
    # as the call the model made, with its own reasoning, and that call's result. Sent instead of `user` where the
    # service takes it. The model was trained to go on from its own reasoning until it has answered
    # (developers.openai.com/cookbook/articles/gpt-oss/handle-raw-cot); as one text it starts cold at every step.
    turns: tuple = ()


@dataclass(slots=True)
class Usage:
    prompt: int = 0
    completion: int = 0         # includes hidden reasoning tokens
    reasoning: int = 0
    cached: int = 0
    total: int = 0

    @property
    def counted(self) -> int:
        """Tokens that count toward the service's limits (cached prompt tokens do not)."""
        return max(0, self.prompt - self.cached) + self.completion


@dataclass(slots=True)
class RateHeaders:
    """The x-ratelimit-* response headers, as numbers. None when a header was absent."""
    limit_requests: int | None = None        # per DAY
    remaining_requests: int | None = None
    reset_requests_s: float | None = None
    limit_tokens: int | None = None          # per MINUTE
    remaining_tokens: int | None = None
    reset_tokens_s: float | None = None
    retry_after_s: float | None = None
    at: float = 0.0                          # when they were received (epoch seconds)

    def present(self) -> list[str]:
        """Names of the values that were sent (for the live smoke test)."""
        return [k for k in ("limit_requests", "remaining_requests", "reset_requests_s", "limit_tokens",
                            "remaining_tokens", "reset_tokens_s", "retry_after_s") if getattr(self, k) is not None]


@dataclass(slots=True)
class ChatResult:
    data: dict
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    request_id: str = ""
    finish_reason: str = "stop"
    headers: RateHeaders = field(default_factory=RateHeaders)
    ms: int = 0
    reasoning: str = ""         # what the model thought before this reply (only asked for with req.turns); never logged


class AIError(Exception):
    """Base of every AI failure. `code` is a short machine code; str(e) is a plain sentence."""
    code = "ai_error"
    default_message = "The AI service could not answer."
    http_status: int | None = None     # set by GroqProvider for HTTP errors
    error_code: str = ""               # the service's short error code or type (never its message)

    def __init__(self, message: str = ""):
        super().__init__(message or self.default_message)

    @property
    def message(self) -> str:
        return str(self)


class QuotaExhausted(AIError):
    """The free allowance is used up for now; the ask pauses until resume_at (epoch seconds)."""
    code = "quota"
    default_message = "The free AI allowance is used up for now."

    def __init__(self, message: str = "", *, resume_at: float = 0.0, source: str = "groq"):
        super().__init__(message)
        self.resume_at = float(resume_at)
        self.source = source        # groq|ledger|headers


class SpendLimit(QuotaExhausted):
    """The spending limit set on the AI service's billing page is reached: no request is answered until somebody
    raises it there, so nothing waits for it. What a run has done is kept, as when the allowance is used up."""
    code = "spend"
    default_message = "The AI account's spending limit is reached."


class RequestTooLarge(AIError):
    """Too large for the service. `output_limit` is the most output tokens a request may ask for, when the service
    said so (Groq's free tier caps some models' output per minute: "Request too large ... (OTPM): Limit 1000")."""
    code = "too_large"
    default_message = "This request is too large for the AI service."

    def __init__(self, message: str = "", *, output_limit: int | None = None):
        super().__init__(message)
        self.output_limit = output_limit


class OutputTruncated(AIError):
    """The answer was cut off (finish_reason "length"). `usage` says what it cost, when known. `partial` is the
    text written before the cut, for a request with functions whose reply was text (in memory only: never logged);
    askagent keeps its whole lines when asking again does not help."""
    code = "truncated"
    default_message = "The AI service's answer was cut off."

    def __init__(self, message: str = "", *, usage: Usage | None = None, partial: str = ""):
        super().__init__(message)
        self.usage = usage
        self.partial = partial


class BadOutput(AIError):
    """The answer did not match the schema or could not be read. `usage` says what it cost, when known.
    `draft` is the answer the service refused for not matching the schema's strict form, when it sent it back
    (a JSON object, in memory only: never stored or logged); only PLAN and REFINE read it, through their own checks."""
    code = "bad_output"
    default_message = "The AI service's answer could not be read."

    def __init__(self, message: str = "", *, usage: Usage | None = None, draft: dict | None = None):
        super().__init__(message)
        self.usage = usage
        self.draft = draft


class AuthFailed(AIError):
    code = "auth"
    default_message = "The AI service refused this site's key."


class TlsFailed(AIError):
    code = "tls"
    default_message = "This computer cannot check the AI service's certificate."


class ProviderUnavailable(AIError):
    """The service is down or busy (5xx, 498, network errors, timeouts); try again at retry_at."""
    code = "unavailable"
    default_message = "The AI service is busy or cannot be reached."

    reason = ""                        # an exception type name or "HTTP 503", for logs
    offline = False                    # the request never left this computer: it has no internet connection

    def __init__(self, message: str = "", *, retry_at: float = 0.0):
        super().__init__(message)
        self.retry_at = float(retry_at)


class Refused(AIError):
    """Any other 400/422: a request we built that the service would not take."""
    code = "refused"
    default_message = "The AI service refused this request."


class UnsupportedParam(Refused):
    """A 400 that names one request parameter the model does not take (for example include_reasoning).
    llm.call drops that parameter for this process and sends the request again at once."""

    def __init__(self, message: str = "", *, param: str = ""):
        super().__init__(message)
        self.param = param


class Stopped(AIError):
    code = "stopped"
    default_message = "Stopped while waiting for the AI service."


class RateLimited(AIError):
    """A 429. Raised by Provider.chat; llm.call either waits (minute limit) or turns it into QuotaExhausted."""
    code = "rate_limited"
    default_message = "The AI service's rate limit was reached."

    def __init__(self, message: str = "", *, headers: RateHeaders | None = None, day_signal: bool = False,
                 retry_s: float | None = None):
        super().__init__(message)
        self.headers = headers if headers is not None else RateHeaders()
        self.day_signal = day_signal
        self.retry_s = retry_s
