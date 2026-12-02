"""Official DeepSeek chat transport. Callers always pass through funded admission."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from re import fullmatch
from time import monotonic, sleep

import httpx
from jsonschema import Draft202012Validator, ValidationError

from ..repositories.hosted_usage import HostedAdmissionError
from ..telemetry import event

ENDPOINT = "https://api.deepseek.com/chat/completions"
MAX_RESPONSE_BYTES = 2_000_000


@dataclass(frozen=True)
class HostedUsageReport:
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_tokens: int | None = None
    total_tokens: int | None = None

    @classmethod
    def parse(cls, value):
        value = value if isinstance(value, dict) else {}
        details = value.get("completion_tokens_details")
        def count(value):
            return value if type(value) is int and value >= 0 else None
        incoming = count(value.get("prompt_tokens"))
        cached = count(value.get("prompt_cache_hit_tokens"))
        return cls(incoming, count(value.get("completion_tokens")),
                   count(details.get("reasoning_tokens")) if isinstance(details, dict) else None,
                   cached if incoming is not None and cached is not None and cached <= incoming else None,
                   count(value.get("total_tokens")))


class DeepSeekError(Exception):
    def __init__(self, category, status_code=None, *, dispatched=False, retry_after=None, usage=None, finish=None):
        self.category, self.status_code = category, status_code
        self.dispatched, self.retry_after = dispatched, retry_after
        self.usage = usage or HostedUsageReport()
        self.finish = finish
        super().__init__(category)


@dataclass(frozen=True)
class DeepSeekRoute:
    model: str
    max_input_tokens: int
    max_output_tokens: int
    timeout: int
    thinking: bool = False

    def __post_init__(self):
        if (not isinstance(self.model, str) or not fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", self.model)
                or any(type(value) is not int or value <= 0 for value in (
                    self.max_input_tokens, self.max_output_tokens, self.timeout))
                or self.max_output_tokens > 393216 or self.timeout > 600
                or type(self.thinking) is not bool):
            raise ValueError("Invalid hosted DeepSeek route.")


@dataclass(frozen=True)
class DeepSeekCompletion:
    content: str
    value: dict | None
    usage: HostedUsageReport
    finish: str


def retry_delay(headers):
    raw = headers.get("Retry-After", "")
    if raw.isascii() and raw.isdecimal() and len(raw) <= 9:
        return min(86400, int(raw))
    try:
        return min(86400, max(0, int((parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds())))
    except (ValueError, TypeError, OverflowError):
        return None


class DeepSeekChat:
    def __init__(self, key, ledger, prices, *, http_client=None):
        if not key or ledger is None:
            raise ValueError("Hosted inference requires a backend key and usage ledger.")
        self._client = http_client or httpx.Client(trust_env=False, follow_redirects=False)
        self._key, self.ledger, self.prices = key, ledger, dict(prices)

    def close(self):
        self._client.close()

    @staticmethod
    def prepare(route, messages, *, schema=None, stream=False):
        if not messages or any(row.get("role") not in {"system", "user", "assistant"}
                               or not isinstance(row.get("content"), str) for row in messages):
            raise DeepSeekError("provider_invalid_request")
        if schema is not None:
            messages = [{"role": "system", "content": "Return one JSON object matching this schema. Example notation: "
                         "the output starts with { and ends with }. Do not output Markdown. JSON Schema:\n"
                         + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))}, *messages]
        body = {"model": route.model, "messages": messages, "max_tokens": route.max_output_tokens,
                "thinking": {"type": "enabled" if route.thinking else "disabled"},
                "response_format": {"type": "json_object" if schema is not None else "text"}, "stream": stream}
        if stream:
            body["stream_options"] = {"include_usage": True}
        # Conservative UTF-8 envelope plus message/template overhead. Reserve the configured bound.
        if len(json.dumps(body, ensure_ascii=False).encode()) + 128 > route.max_input_tokens:
            raise DeepSeekError("model_context_too_large")
        return body

    def complete(self, route, messages, *, user, lane, operation, scope=(), schema=None,
                 stream=False, before_dispatch=None):
        body = self.prepare(route, messages, schema=schema, stream=stream)
        price = self.prices.get(route.model)
        if price is None:
            raise DeepSeekError("provider_pricing_unavailable")
        key = sha256(json.dumps([user, lane, scope, body], sort_keys=True).encode()).hexdigest()
        operation_key = sha256(f"{operation}:{key}".encode()).hexdigest()
        started = monotonic()
        try:
            ticket = self.ledger.admit(
                user=user, lane=lane, model=route.model, duplicate_key=key, operation_key=operation_key,
                incoming=route.max_input_tokens,
                outgoing=route.max_output_tokens, price=price, lease_seconds=2 * route.timeout + 30,
            )
        except HostedAdmissionError as exc:
            event("hosted_provider_admission", operation_id=operation, provider="DeepSeek", model=route.model,
                  lane=lane, outcome="blocked", reason=exc.category, dispatch_count=0)
            raise DeepSeekError(exc.category, retry_after=exc.retry_after) from None

        usage, status, category, finish, cooldown = HostedUsageReport(), None, "dispatch_unknown", None, None
        dispatched = False
        try:
            if before_dispatch:
                before_dispatch()
            dispatched = True
            response = self._request(body, route.timeout)
            status = 200
            content, finish, usage = self._completion(response)
            value = None
            if schema is not None:
                try:
                    value = json.loads(content, parse_constant=_reject_constant)
                    if not isinstance(value, dict):
                        raise ValueError
                    Draft202012Validator(schema).validate(value)
                except (ValueError, ValidationError, RecursionError):
                    raise DeepSeekError("invalid_provider_json", status, dispatched=True, usage=usage, finish=finish) from None
            category = "success"
            return DeepSeekCompletion(content, value, usage, finish)
        except DeepSeekError as exc:
            usage, status, category, finish = exc.usage, exc.status_code, exc.category, exc.finish
            dispatched = exc.dispatched
            if status in {401, 402, 403, 429, 500, 502, 503, 504}:
                minimum = 300 if status in {401, 402, 403} else 15
                cooldown = self.ledger.clock() + timedelta(seconds=max(minimum, exc.retry_after or 0))
            raise
        finally:
            if category == "dispatch_unknown" and not dispatched:
                category = "not_dispatched"
            try:
                self.ledger.settle(ticket, usage, status=status, category=category,
                                   dispatched=dispatched, cooldown=cooldown)
            except HostedAdmissionError as exc:
                raise DeepSeekError(exc.category, dispatched=dispatched, usage=usage) from None
            finally:
                event("hosted_provider_attempt", operation_id=operation, provider="DeepSeek",
                      model=route.model, lane=lane, outcome=category, status=status, finish_reason=finish,
                      dispatch_count=int(dispatched), duration_ms=round((monotonic() - started) * 1000, 2),
                      **vars(usage))

    def _request(self, body, timeout):
        deadline = monotonic() + timeout
        for attempt in range(2):
            remaining = max(0.1, deadline - monotonic())
            try:
                with self._client.stream("POST", ENDPOINT, json=body,
                                         headers={"Authorization": f"Bearer {self._key}", "Accept-Encoding": "identity"},
                                         timeout=httpx.Timeout(remaining, connect=min(5, remaining)),
                                         follow_redirects=False) as response:
                    status = response.status_code
                    if status != 200:
                        category = {
                            400: "provider_invalid_request", 401: "provider_credentials",
                            402: "provider_balance_exhausted", 403: "provider_credentials",
                            404: "provider_model_unavailable", 422: "provider_invalid_request",
                            429: "provider_rate_limited", 504: "provider_timeout",
                        }.get(status, "provider_busy" if status >= 500 else "provider_http_error")
                        raise DeepSeekError(category, status, dispatched=True, retry_after=retry_delay(response.headers))
                    chunks, size = [], 0
                    if response.headers.get("Content-Encoding", "identity") != "identity":
                        raise DeepSeekError("invalid_provider_response", 200, dispatched=True)
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > MAX_RESPONSE_BYTES:
                            raise DeepSeekError("provider_response_limit", 200, dispatched=True)
                        if monotonic() > deadline:
                            raise DeepSeekError("provider_timeout", 200, dispatched=True)
                        chunks.append(chunk)
                    payload = b"".join(chunks)
                    return self._sse(payload) if body["stream"] else json.loads(payload)
            except (httpx.ConnectTimeout, httpx.ConnectError):
                # A socket connection error occurs before an HTTP request can be sent.
                if attempt or deadline - monotonic() <= 0.25:
                    raise DeepSeekError("provider_connect_failed") from None
                event("hosted_provider_connect_retry", provider="DeepSeek", model=body["model"], dispatched=False)
                sleep(0.25)
            except httpx.TimeoutException:
                raise DeepSeekError("provider_timeout", dispatched=True) from None
            except httpx.HTTPError:
                raise DeepSeekError("provider_transport_error", dispatched=True) from None
            except (ValueError, UnicodeError, KeyError, TypeError, AttributeError, RecursionError):
                raise DeepSeekError("invalid_provider_response", 200, dispatched=True) from None

    @staticmethod
    def _sse(payload):
        parts, finish, usage = [], None, None
        for line in payload.splitlines():
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return {"choices": [{"message": {"content": "".join(parts)}, "finish_reason": finish}], "usage": usage}
            chunk = json.loads(data)
            if chunk.get("error"):
                raise DeepSeekError("incomplete_response", 200, dispatched=True)
            if chunk.get("usage") is not None:
                usage = chunk["usage"]
            for choice in chunk["choices"]:
                delta = choice["delta"].get("content")
                if delta is not None:
                    parts.append(delta)
                if choice.get("finish_reason") is not None:
                    finish = choice["finish_reason"]
        raise DeepSeekError("incomplete_response", 200, dispatched=True, usage=HostedUsageReport.parse(usage))

    @staticmethod
    def _completion(response):
        usage = HostedUsageReport.parse(response.get("usage")) if isinstance(response, dict) else HostedUsageReport()
        try:
            if response.get("error"):
                raise ValueError
            choice, = response["choices"]
            content, finish = choice["message"]["content"], choice["finish_reason"]
        except (AttributeError, KeyError, TypeError, ValueError):
            raise DeepSeekError("invalid_provider_response", 200, dispatched=True, usage=usage) from None
        if finish != "stop":
            raise DeepSeekError("truncated" if finish == "length" else "incomplete_response", 200,
                                dispatched=True, usage=usage, finish="length" if finish == "length" else "other")
        if not isinstance(content, str) or not content.strip():
            raise DeepSeekError("empty_provider_response", 200, dispatched=True, usage=usage, finish=finish)
        return content, finish, usage


def _reject_constant(_value):
    raise ValueError("Invalid JSON constant.")


def hosted_failure_message(category):
    """Safe UI text for failures from the normalized hosted transport."""
    if category == "provider_budget_exhausted":
        return "CiteWise’s AI budget is exhausted. Please try again after it resets."
    if category == "provider_timeout":
        return "The AI provider took too long to respond. Please try again later."
    if category in {"truncated", "incomplete_response", "empty_provider_response", "invalid_provider_json"}:
        return "The AI provider returned an incomplete or unusable result."
    return "The AI provider is temporarily unavailable. Please try again later."
