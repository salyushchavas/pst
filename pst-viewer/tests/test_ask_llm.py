"""The Groq client, retry matrix and limits (spec 5.5, 6, 4.2.2-4.2.3), against a local HTTP fake of Groq.
Nothing here talks to the real service: the fake listens on 127.0.0.1 and the provider is pointed at it."""
import json
import logging
import os
import ssl
import urllib.error

import pytest

from fake_ai import FakeClock, FakeGroqServer
from pstviewer import config, llm, prompts
from pstviewer.aitypes import (AuthFailed, BadOutput, ChatRequest, OutputTruncated, ProviderUnavailable,
                               QuotaExhausted, RateHeaders, RateLimited, Refused, RequestTooLarge, SpendLimit, Stopped, TlsFailed)
from pstviewer.ratelimit import DAY, PROBE_SECONDS, Ledger, Limiter

KEY = "gsk_TEST_fake_key_0123456789abcdef"
FORBIDDEN_BODY_KEYS = {"tools", "tool_choice", "stream", "reasoning_format", "logprobs", "n", "name", "seed", "user"}


@pytest.fixture()
def server(monkeypatch):
    monkeypatch.setattr(config, "_ALLOW_LOOPBACK_HTTP", True)
    with FakeGroqServer() as s:
        yield s


@pytest.fixture()
def provider(server):
    return llm.GroqProvider(KEY, "openai/gpt-oss-120b", server.url, 5)


@pytest.fixture()
def clock():
    return FakeClock(1_718_000_000.0)


@pytest.fixture()
def limiter(tmp_path, clock):
    return Limiter(Ledger(tmp_path / "ai-ledger.json", "openai/gpt-oss-120b"), tpm=8000, rpd=1000, tpd=200_000,
                   clock=clock, sleep=clock.sleep)


def req(purpose="extract", max_out=500, user="Read this.") -> ChatRequest:
    schema = prompts.extract_schema(["candidate_name", "rate"])
    return ChatRequest(purpose=purpose, system="You read emails.", user=user, schema_name="extract", schema=schema,
                       max_output_tokens=max_out, effort="low", est_input_tokens=200)


def go(provider, limiter, r=None, *, stop=lambda: False):
    waits = []
    result = llm.call(provider, limiter, r or req(), should_stop=stop, on_wait=lambda s, why: waits.append((s, why)))
    return result, waits


ROWS = {"rows": [{"about": "Nikhil Varmaan", "about_cite": "E1.B1", "facts": []}]}


# ---------------------------------------------------------------------------------------------- the request
def test_body_has_exactly_the_right_keys(server, provider):
    server.ok(ROWS)
    result = provider.chat(req())
    body = server.requests[0]["body"]
    assert body["include_reasoning"] is False
    assert body["reasoning_effort"] == "low"
    assert body["temperature"] == 0
    assert body["max_completion_tokens"] == 500
    rf = body["response_format"]
    assert rf["type"] == "json_schema" and rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["name"] == "extract"
    assert not FORBIDDEN_BODY_KEYS & set(body)
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert server.requests[0]["path"] == "/openai/v1/chat/completions"
    assert server.requests[0]["headers"]["authorization"] == f"Bearer {KEY}"
    assert result.data == ROWS
    assert result.usage.prompt == 300 and result.usage.reasoning == 80
    assert result.request_id == "req_fake_01"


def test_usage_and_cached_tokens(server, provider):
    server.ok(ROWS, prompt=1000, completion=200, cached=600)
    u = provider.chat(req()).usage
    assert (u.prompt, u.completion, u.cached, u.total) == (1000, 200, 600, 1200)
    assert u.counted == 1000 - 600 + 200


def test_rate_headers_parsed(server, provider):
    server.ok(ROWS, headers={"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "6120",
                             "x-ratelimit-reset-tokens": "2m59.56s", "x-ratelimit-limit-requests": "1000",
                             "x-ratelimit-remaining-requests": "998", "x-ratelimit-reset-requests": "1m26.4s"})
    h = provider.chat(req()).headers
    assert h.limit_tokens == 8000 and h.remaining_tokens == 6120
    assert h.reset_tokens_s == pytest.approx(179.56)
    assert h.limit_requests == 1000 and h.remaining_requests == 998
    assert h.reset_requests_s == pytest.approx(86.4)


@pytest.mark.parametrize("s,want", [("2m59.56s", 179.56), ("7.66s", 7.66), ("1h2m3s", 3723), ("120ms", 0.12),
                                    ("2.077s", 2.077), ("1m26.4s", 86.4), ("30", 30.0)])
def test_parse_duration(s, want):
    assert llm.parse_duration(s) == pytest.approx(want)


@pytest.mark.parametrize("s", ["", "soon", "-3s", "5 parsecs"])
def test_parse_duration_unreadable(s):
    assert llm.parse_duration(s) is None


# ---------------------------------------------------------------------------------------------- the 5.5 matrix
def test_success_counts_in_the_ledger(server, provider, limiter, clock):
    server.ok(ROWS, prompt=900, completion=300, cached=500)
    result, waits = go(provider, limiter)
    assert result.data == ROWS and waits == []
    assert limiter.ledger.window(clock())["tokens"] == 900 - 500 + 300


def test_length_is_output_truncated(server, provider, limiter):
    server.ok(ROWS, finish_reason="length", completion=500)
    with pytest.raises(OutputTruncated) as ei:
        go(provider, limiter)
    assert ei.value.usage.completion == 500


def test_json_validate_failed_is_bad_output(server, provider, limiter):
    server.error(400, code="json_validate_failed", message="output did not match")
    with pytest.raises(BadOutput):
        go(provider, limiter)


@pytest.mark.parametrize("code", ["tool_use_failed", "output_parse_failed"])
def test_a_reply_the_service_could_not_parse_is_bad_output_and_sent_again(server, provider, limiter, code):
    """Groq's output_parse_failed (seen live: a malformed function call) is the model's fault on this try, like
    tool_use_failed: BadOutput (sent again), never a refusal that ends the answer."""
    server.error(400, code=code, message="Parsing failed")
    with pytest.raises(BadOutput):
        go(provider, limiter)


def test_not_json_is_bad_output(server, provider, limiter):
    server.push(200, {"choices": [{"finish_reason": "stop", "message": {"content": "not json"}}], "usage": {}})
    with pytest.raises(BadOutput):
        go(provider, limiter)


def test_oversized_body_is_bad_output(server, provider, limiter):
    server.push(200, b"{" + b" " * (llm.MAX_BODY + 10) + b"}")
    with pytest.raises(BadOutput):
        go(provider, limiter)


@pytest.mark.parametrize("status,code", [(413, None), (400, "context_length_exceeded")])
def test_too_large(server, provider, limiter, status, code):
    server.error(status, code=code, message="Request too large")
    with pytest.raises(RequestTooLarge):
        go(provider, limiter)


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failed(server, provider, limiter, status):
    """A refused key switches Ask off site-wide, so it takes two refusals in a row, a short wait apart."""
    server.error(status, type_="authentication_error", message="Invalid API Key")
    server.error(status, type_="authentication_error", message="Invalid API Key")
    with pytest.raises(AuthFailed):
        go(provider, limiter)
    assert len(server.requests) == 2


def test_one_stray_403_is_retried(server, provider, limiter):
    server.error(403, type_="permission_error", message="blocked")
    server.ok(ROWS)
    result, waits = go(provider, limiter)
    assert result.data == ROWS and len(server.requests) == 2
    assert waits == [(llm.BACKOFF[0], "server_busy")]


@pytest.mark.parametrize("status", [400, 404, 422])
def test_other_client_errors_refused(server, provider, limiter, status):
    server.error(status, message="something else")
    with pytest.raises(Refused):
        go(provider, limiter)
    assert len(server.requests) == 1


def test_a_reached_spending_limit_is_told_as_that_and_not_sent_again(server, provider, limiter):
    server.error(400, code="spend_limit_reached", message="Organization has blocked API access because a spend alert threshold was met.")
    with pytest.raises(SpendLimit):
        go(provider, limiter)
    assert len(server.requests) == 1


def test_redirect_not_followed(server, provider, limiter):
    server.push(302, {}, headers={"Location": "http://127.0.0.1:1/elsewhere"})
    with pytest.raises(Refused):
        go(provider, limiter)
    assert len(server.requests) == 1


def test_include_reasoning_fallback(server, provider, limiter):
    server.error(400, message="property 'include_reasoning' is unsupported")
    server.ok(ROWS)
    result, _ = go(provider, limiter)
    assert result.data == ROWS
    assert len(server.requests) == 2
    assert server.requests[0]["body"]["include_reasoning"] is False
    assert "include_reasoning" not in server.requests[1]["body"]
    assert provider.send_include_reasoning is False


def test_minute_429_waits_and_retries(server, provider, limiter, clock):
    t0 = clock()
    server.error(429, code="rate_limit_exceeded", message="Rate limit reached for tokens per minute (TPM). "
                 "Please try again in 8.5s.", headers={"retry-after": "9"})
    server.ok(ROWS)
    result, waits = go(provider, limiter)
    assert result.data == ROWS
    assert waits and waits[0][1] == "minute_limit" and 8.5 <= waits[0][0] <= 11
    assert 8.5 <= clock() - t0 <= 11


def test_five_minute_429s_pause_the_ask(server, provider, limiter):
    for _ in range(5):
        server.error(429, message="Rate limit reached (TPM). Please try again in 2s.", headers={"retry-after": "2"})
    with pytest.raises(QuotaExhausted):
        go(provider, limiter)
    assert len(server.requests) == 5


def test_day_limit_gives_resume_at_from_try_again(server, provider, limiter, clock):
    msg = "Rate limit reached for model on tokens per day (TPD): Limit 200000. Please try again in 7m12.5s."
    server.error(429, code="rate_limit_exceeded", message=msg)
    with pytest.raises(QuotaExhausted) as ei:
        go(provider, limiter)
    assert ei.value.resume_at == pytest.approx(clock() + 432.5, abs=1.5)
    assert len(server.requests) == 1


def test_retry_text_never_stored(server, provider, limiter, tmp_path):
    msg = "Rate limit reached on tokens per day (TPD). Please try again in 7m12.5s. Org org_SECRETORG123."
    server.error(429, message=msg)
    with pytest.raises(QuotaExhausted) as ei:
        go(provider, limiter)
    text = " ".join(map(str, (ei.value, ei.value.args, vars(ei.value) if hasattr(ei.value, "__dict__") else "")))
    assert "SECRETORG" not in text and "try again" not in text
    assert "SECRETORG" not in (tmp_path / "ai-ledger.json").read_text() if (tmp_path / "ai-ledger.json").exists() else True


def test_5xx_backoff_then_unavailable(server, provider, limiter, clock):
    t0 = clock()
    for _ in range(5):
        server.error(503, message="Service Unavailable")
    with pytest.raises(ProviderUnavailable) as ei:
        go(provider, limiter)
    assert len(server.requests) == 5
    # growing short waits (S4: 2, 10, 30, 60 s), then a first pause of a minute, never a fixed five minutes
    assert clock() - t0 == pytest.approx(2 + 10 + 30 + 60, abs=1)
    assert ei.value.retry_at == pytest.approx(clock() + 60, abs=2)


def test_498_then_ok(server, provider, limiter):
    server.error(498, message="flex capacity")
    server.ok(ROWS)
    result, waits = go(provider, limiter)
    assert result.data == ROWS and waits[0][1] == "server_busy"


def test_stop_while_waiting(server, provider, limiter):
    for _ in range(3):
        server.error(503)
    with pytest.raises(Stopped):
        go(provider, limiter, stop=lambda: len(server.requests) >= 1)
    assert len(server.requests) == 1        # never cut off mid-request, never retried after Stop


class _SleepingComputer(FakeClock):
    """A fake clock whose computer goes to sleep once: wait step number `at_step` lasts `gap` more seconds."""

    def __init__(self, start: float, *, at_step: int, gap: float):
        super().__init__(start)
        self.steps, self.at_step, self.gap = 0, at_step, gap

    def sleep(self, seconds: float) -> None:
        self.steps += 1
        super().sleep(seconds + (self.gap if self.steps == self.at_step else 0.0))


def test_wait_ends_when_the_computer_wakes_after_the_limit_cleared(server, provider, tmp_path):
    """A computer that sleeps during a per-minute wait has already waited: the ask goes on at the wake instead
    of finishing the wait (eval S4: a 29 s wait, 819 s of lid-closed sleep, then 9 s more of waiting)."""
    clock = _SleepingComputer(1_718_000_000.0, at_step=10, gap=819.0)
    lim = Limiter(Ledger(tmp_path / "ai-ledger.json", "openai/gpt-oss-120b"), tpm=8000, rpd=1000, tpd=200_000,
                  clock=clock, sleep=clock.sleep)
    server.ok(ROWS, headers={"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "300",
                             "x-ratelimit-reset-tokens": "29s"})
    server.ok(ROWS)
    go(provider, lim)
    t0 = clock()
    result, waits = go(provider, lim)       # remaining_tokens < est: wait for the minute to refill
    assert result.data == ROWS and len(server.requests) == 2
    assert [why for _, why in waits] == ["minute_limit"] and waits[0][0] == pytest.approx(29, abs=0.5)
    assert clock.steps == 10                # no step after the wake
    assert clock() - t0 == pytest.approx(10 + 819, abs=0.5)


def test_wait_with_a_clock_that_stands_still_ends_after_its_seconds(tmp_path):
    slept = []
    lim = Limiter(Ledger(tmp_path / "ai-ledger.json", "m"), tpm=8000, rpd=1000, tpd=200_000,
                  clock=lambda: 1_718_000_000.0, sleep=slept.append)
    llm._wait(lim, 2.5, "minute_limit", lambda: False, lambda s, why: None)
    assert slept == [1.0, 1.0, 0.5]


def test_connection_refused_is_unavailable(monkeypatch, limiter, clock):
    monkeypatch.setattr(config, "_ALLOW_LOOPBACK_HTTP", True)
    p = llm.GroqProvider(KEY, "m", "http://127.0.0.1:9/openai/v1", 2)
    with pytest.raises(ProviderUnavailable):
        p.chat(req())


def test_tls_handshake_trouble_is_transient(server, limiter):
    """https to a server that does not speak TLS (like a handshake cut short): a blip, retried, never `tls`."""
    p = llm.GroqProvider(KEY, "m", f"https://127.0.0.1:{server.port}/openai/v1", 5)
    with pytest.raises(ProviderUnavailable):
        p.chat(req())


@pytest.mark.parametrize("reason,expected", [
    (ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get local issuer certificate"),
     TlsFailed),
    (ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING"), ProviderUnavailable),
    (ssl.SSLError(1, "TLSV1_ALERT_INTERNAL_ERROR"), ProviderUnavailable),
    (ConnectionResetError(54, "Connection reset by peer"), ProviderUnavailable),
])
def test_only_certificate_failures_are_tls(monkeypatch, reason, expected):
    """Only an unverifiable certificate is permanent (Ask is switched off); other TLS errors pause and retry."""
    def fail(*_a, **_k):
        raise urllib.error.URLError(reason)
    monkeypatch.setattr(llm, "_urlopen", fail)
    p = llm.GroqProvider(KEY, "m", "https://api.example.test/openai/v1", 5)
    with pytest.raises(expected):
        p.chat(req())


def test_http_url_refused_without_test_flag(server):
    with pytest.raises(ValueError):
        llm.GroqProvider(KEY, "m", "http://api.groq.com/openai/v1", 5)
    config._ALLOW_LOOPBACK_HTTP = False
    try:
        with pytest.raises(ValueError):
            llm.GroqProvider(KEY, "m", server.url, 5)
    finally:
        config._ALLOW_LOOPBACK_HTTP = True


# ---------------------------------------------------------------------------------------------- the key
def test_key_never_leaks(server, provider, limiter, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    assert KEY not in repr(provider) and KEY not in str(provider)
    errors = []
    for status in (401, 400, 503, 429):
        server.error(status, message=f"bad request {KEY[:10]}")
    for _ in range(4):
        try:
            provider.chat(req())
        except Exception as e:      # noqa: BLE001
            errors.append(e)
    server.ok(ROWS)
    go(provider, limiter)
    blob = caplog.text + " ".join(repr(e) + str(e) + repr(e.args) for e in errors)
    assert KEY not in blob and KEY[:10] not in blob
    for f in tmp_path.glob("ai-ledger.json*"):
        assert KEY not in f.read_text()
    assert KEY not in json.dumps({k: str(v) for k, v in vars(provider).items() if "key" not in k.lower()})


def test_provider_settings_only_when_enabled(monkeypatch):
    assert llm.provider_settings() is None            # conftest removed the key
    monkeypatch.setattr(config, "_GROQ_KEY", KEY)
    s = llm.provider_settings()
    assert set(s) == {"provider", "key", "model", "base_url", "timeout"}
    assert s["key"] == KEY and s["base_url"].startswith("https://")
    p = llm.make_provider(s)
    assert isinstance(p, llm.GroqProvider) and KEY not in repr(p)
    assert KEY not in json.dumps(config.ask_info())


def test_no_key_in_environment():
    assert "GROQ_API_KEY" not in os.environ


# ---------------------------------------------------------------------------------------------- limiter and ledger
def _result(prompt, completion, cached=0):
    from fake_ai import chat_result
    return chat_result({}, prompt=prompt, completion=completion, cached=cached)


def test_minute_window_with_fake_clock(limiter, clock):
    assert limiter.before(3000) == 0
    limiter.after(_result(2500, 500))               # 3000 counted
    assert limiter.before(3000) == 0                # 6000 <= 0.9 * 8000
    limiter.after(_result(2500, 500))
    wait = limiter.before(3000)                     # 9000 > 7200: wait for the first to leave the minute
    assert 0 < wait <= 60
    clock.advance(wait + 0.1)
    assert limiter.before(3000) == 0


def test_cached_tokens_not_counted(limiter, clock):
    limiter.after(_result(6000, 200, cached=5800))   # counted 400
    assert limiter.before(6000) == 0
    assert limiter.ledger.window(clock())["tokens"] == 400


def test_request_larger_than_a_minute_refused(limiter):
    with pytest.raises(RequestTooLarge):
        limiter.before(9000)


def test_ledger_entries_age_out_after_24h(tmp_path, clock):
    led = Ledger(tmp_path / "l.json", "m")
    led.record(prompt=1000, cached=0, completion=0, t=clock())
    assert led.window(clock())["tokens"] == 1000
    assert led.window(clock() + DAY - 10)["tokens"] == 1000
    assert led.window(clock() + DAY + 10)["tokens"] == 0


def test_rolling_day_resume_from_age_out_and_one_probe_per_10_min(tmp_path, clock):
    led = Ledger(tmp_path / "l.json", "m")
    t0 = clock()
    for i in range(10):
        led.record(prompt=19_000, cached=0, completion=500, t=t0 - 3600 + i * 60)   # 195,000 tokens in the window
    lim = Limiter(led, tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep)
    assert lim.before(4000) == 0                      # the probe goes through
    lim.after(_result(3000, 500))
    with pytest.raises(QuotaExhausted) as ei:
        lim.before(4000)
    resume = ei.value.resume_at
    assert resume <= t0 + PROBE_SECONDS + 1
    assert resume > clock()
    clock.advance(PROBE_SECONDS + 1)
    assert lim.before(4000) == 0                      # one more probe after 10 minutes


def test_the_day_probe_is_kept_through_its_own_retries(tmp_path, clock, server, provider):
    """The ledger says the day is used up, so one request goes as the probe. The service is busy once: the retry
    goes on under the same probe instead of pausing the ask for 10 minutes before the service ever answered.
    Once it is answered, the next request waits for the next probe."""
    led = Ledger(tmp_path / "l.json", "m")
    t0 = clock()
    for i in range(10):
        led.record(prompt=19_000, cached=0, completion=500, t=t0 - 3600 + i * 60)   # 195,000 tokens in the window
    lim = Limiter(led, tpm=8000, rpd=1000, tpd=200_000, clock=clock, sleep=clock.sleep)
    server.error(503, message="Service Unavailable")
    server.ok(ROWS)
    result, waits = go(provider, lim)
    assert result.data == ROWS and len(server.requests) == 2 and waits == [(llm.BACKOFF[0], "server_busy")]
    with pytest.raises(QuotaExhausted):
        go(provider, lim)
    assert len(server.requests) == 2
    server.error(503, message="Service Unavailable")
    clock.advance(PROBE_SECONDS + 1)
    with pytest.raises(Stopped):
        go(provider, lim, stop=lambda: len(server.requests) >= 3)
    with pytest.raises(QuotaExhausted):                 # a probe given up still counts as this period's probe
        go(provider, lim)


def test_age_out_at_is_when_old_entries_leave(tmp_path):
    led = Ledger(tmp_path / "l.json", "m")
    now = 1_718_000_000.0
    led.record(prompt=150_000, cached=0, completion=0, t=now - 3600)
    led.record(prompt=40_000, cached=0, completion=0, t=now - 600)
    at = led.age_out_at(now, need_tokens=20_000, tpd=200_000, rpd=1000)
    assert at == pytest.approx(now - 3600 + DAY, abs=2)


def test_headers_remaining_requests_pause(limiter, clock):
    h = RateHeaders(remaining_requests=1, reset_requests_s=50.0, at=clock())
    from fake_ai import chat_result
    limiter.after(chat_result({}, prompt=10, completion=10, headers=h))
    with pytest.raises(QuotaExhausted) as ei:
        limiter.before(100)
    assert ei.value.resume_at == pytest.approx(clock() + 50 + 30)


def test_on_rate_limited_minute_and_day(limiter, clock):
    minute = RateLimited(headers=RateHeaders(retry_after_s=8.0, at=clock()), retry_s=8.0)
    assert 8 <= limiter.on_rate_limited(minute) <= 10
    with pytest.raises(QuotaExhausted) as ei:
        limiter.on_rate_limited(RateLimited(headers=RateHeaders(at=clock()), day_signal=True, retry_s=432.5))
    assert ei.value.resume_at == pytest.approx(clock() + 432.5)


def test_ledger_file_is_private_and_tolerates_corruption(tmp_path, clock):
    path = tmp_path / "l.json"
    led = Ledger(path, "m")
    led.record(prompt=10, cached=0, completion=10, t=clock())
    if os.name == "posix":
        assert (path.stat().st_mode & 0o777) == 0o600
    path.write_text("{not json")
    assert Ledger(path, "m").window(clock()) == {"requests": 0, "tokens": 0}


@pytest.mark.parametrize("phrase,code", [
    ("has joined", "start"), ("has started", "start"), ("onboarded", "start"), ("start date confirmed", "start"),
    ("has been placed", "placed"), ("PO issued", "placed"), ("SOW signed", "placed"), ("work order issued", "placed"),
    ("offer accepted", "offer_accepted"), ("accepted the offer", "offer_accepted"),
])
def test_extract_prompt_event_words_are_cues_verify_accepts(phrase, code):
    """Every wording the EXTRACT event rule maps to a code is a strong cue that proves that code."""
    from pstviewer import cues, verify
    assert f'"{phrase}"' in prompts.EXTRACT_SYSTEM
    assert verify.norm_event(phrase) == code
    assert cues.event_cue_ok(code, f"Ravi Kumar {phrase} at Northwind Bank.", "other")


# ---------------------------------------------------------------------------------------------- schemas
def _walk(node, path="$"):
    if isinstance(node, dict):
        yield path, node
        for k, v in node.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{path}[{i}]")


@pytest.mark.parametrize("schema", [prompts.plan_schema(), prompts.extract_schema(["candidate_name", "rate"]),
                                    prompts.refine_schema(["candidate_name", "rate"]), prompts.refine_schema([])])
def test_schemas_are_strict(schema):
    for path, node in _walk(schema):
        if node.get("type") == "object":
            assert node.get("additionalProperties") is False, path
            assert set(node.get("required", [])) == set(node.get("properties", {})), path
        if "enum" in node:
            assert node["enum"], path
            assert None not in node["enum"], path


def test_refine_schema_nullable_enums_use_anyof():
    schema = prompts.refine_schema(["candidate_name", "rate"])
    op = schema["properties"]["ops"]["items"]["properties"]
    for key in ("column", "match", "order", "field", "skill_meaning", "date_meaning"):
        assert "anyOf" in op[key], key
        kinds = [x.get("type") for x in op[key]["anyOf"]]
        assert "null" in kinds and any("enum" in x for x in op[key]["anyOf"]), key


def test_no_midnight_in_new_modules():
    from pathlib import Path
    pkg = Path(llm.__file__).parent
    for name in ("aitypes", "llm", "ratelimit", "mask", "prompts", "askjob", "askstore", "askplan", "askread",
                 "funnel", "units", "verify", "table", "refine", "people", "cues", "preindex", "docworker"):
        f = pkg / f"{name}.py"
        if f.exists():
            assert "midnight" not in f.read_text().lower(), name


def test_json_validate_failed_keeps_the_draft_in_memory(server, provider, limiter, caplog):
    """Extra round G #2: Groq's json_validate_failed error carries the answer it refused (failed_generation).
    BadOutput holds it as a dict (PLAN checks it with its own validation); nothing of it is logged."""
    draft = {"route": "table", "row_kind": "candidate", "skills": ["Java"], "secret_marker": "zq-draft-77"}
    server.push(400, {"error": {"message": "output did not match", "type": "invalid_request_error",
                                "code": "json_validate_failed", "failed_generation": json.dumps(draft)}})
    with caplog.at_level("DEBUG"):
        with pytest.raises(BadOutput) as ei:
            go(provider, limiter)
    assert ei.value.draft == draft
    assert "zq-draft-77" not in caplog.text and "zq-draft-77" not in str(ei.value)


@pytest.mark.parametrize("failed", [None, "not json", "[1, 2]"])
def test_json_validate_failed_without_a_usable_draft(server, provider, limiter, failed):
    err = {"message": "output did not match", "type": "invalid_request_error", "code": "json_validate_failed"}
    if failed is not None:
        err["failed_generation"] = failed
    server.push(400, {"error": err})
    with pytest.raises(BadOutput) as ei:
        go(provider, limiter)
    assert ei.value.draft is None


def test_json_validate_failed_because_the_room_ran_out_is_a_cut_off_answer(server, provider, limiter):
    """Groq answers a JSON reply that hits max_completion_tokens with a 400: sending the same request again is paid
    for and fails the same way, so it is told from an answer of the wrong shape."""
    server.push(400, {"error": {"message": "Failed to validate JSON.", "type": "invalid_request_error",
                                "code": "json_validate_failed", "failed_generation":
                                "max completion tokens reached before generating a valid document"}})
    with pytest.raises(OutputTruncated):
        go(provider, limiter)


OTPM = ("Request too large for model `qwen/qwen3.8-27b` in organization `org_x` service tier `on_demand` on output "
        "tokens per minute (OTPM): Limit 1000, Requested 2000. The request's expected output tokens exceed the "
        "enforced limit; reduce max_tokens (or the request's expected output) and try again.")


def test_output_per_minute_too_large_caps_the_output_and_sends_again(server, provider, limiter):
    """Live qwen/qwen3.8-27b (free tier): every request asking for more than 1000 output tokens got a 429 that no
    wait can fix; the ask looped between 1 s waits and pauses. Now the cap is learned once and the same request
    is sent again asking for 1000, and so is every later one."""
    server.error(429, code="rate_limit_exceeded", message=OTPM)
    server.ok(ROWS)
    server.ok(ROWS)
    result, waits = go(provider, limiter, req(max_out=2000))
    assert result.data == ROWS and not waits
    assert [r["body"]["max_completion_tokens"] for r in server.requests] == [2000, 1000]
    assert provider.output_cap == 1000
    go(provider, limiter, req(max_out=2500))
    assert server.requests[-1]["body"]["max_completion_tokens"] == 1000
    server.ok(ROWS)
    go(provider, limiter, req(max_out=600))
    assert server.requests[-1]["body"]["max_completion_tokens"] == 600


def test_too_large_without_a_usable_output_limit_fails_at_once(server, provider, limiter):
    server.error(429, code="rate_limit_exceeded", message="Request too large for model `m` on tokens per minute "
                 "(TPM): Limit 8000, Requested 9500.")
    with pytest.raises(RequestTooLarge):
        go(provider, limiter, req(max_out=2000))
    assert len(server.requests) == 1 and provider.output_cap is None
    server.error(429, code="rate_limit_exceeded", message=OTPM.replace("Limit 1000", "Limit 200"))
    with pytest.raises(RequestTooLarge):
        go(provider, limiter, req(max_out=2000))
    assert provider.output_cap is None
