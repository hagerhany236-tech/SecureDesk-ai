"""Hosted LLM access: provider abstraction, timeouts, bounded retries, no secret leakage.

Error messages deliberately contain only the HTTP status and the provider's short error
type/code — never the response body or headers — because some providers echo (masked) API
keys in error bodies.
"""
import logging
import time
from dataclasses import dataclass
from typing import Callable, Protocol

import httpx

from .config import Settings

log = logging.getLogger("securedesk.llm")

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class LLMError(Exception):
    def __init__(self, message: str, *, status_code: int | None = None, attempts: int = 1):
        super().__init__(message)
        self.status_code = status_code
        self.attempts = attempts


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: int
    attempts: int


class LLMClient(Protocol):
    provider_name: str
    model: str

    def complete(self, system: str, user: str) -> LLMResult: ...


class _HTTPLLMClient:
    provider_name = "base"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str,
        timeout: float = 30,
        max_retries: int = 2,
        max_tokens: int = 700,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.max_tokens = max_tokens
        self._transport = transport
        self._sleep = sleep

    def __repr__(self) -> str:  # never show the key
        return f"<{type(self).__name__} model={self.model}>"

    # subclasses implement these four
    def _url(self) -> str: ...
    def _headers(self) -> dict: ...
    def _payload(self, system: str, user: str) -> dict: ...
    def _parse(self, data: dict) -> tuple[str, int | None, int | None]: ...

    def complete(self, system: str, user: str) -> LLMResult:
        started = time.monotonic()
        attempts = 0
        last_error: LLMError | None = None
        with httpx.Client(timeout=httpx.Timeout(self.timeout), transport=self._transport) as http:
            while attempts <= self.max_retries:
                attempts += 1
                retry_after = None
                try:
                    resp = http.post(self._url(), headers=self._headers(), json=self._payload(system, user))
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    last_error = LLMError(f"Network error ({type(e).__name__})", attempts=attempts)
                else:
                    if resp.status_code == 200:
                        try:
                            text, pt, ct = self._parse(resp.json())
                        except (KeyError, IndexError, TypeError, ValueError):
                            raise LLMError("Unexpected response format from LLM provider", attempts=attempts)
                        return LLMResult(
                            text=text,
                            model=self.model,
                            prompt_tokens=pt,
                            completion_tokens=ct,
                            latency_ms=int((time.monotonic() - started) * 1000),
                            attempts=attempts,
                        )
                    last_error = LLMError(
                        f"LLM provider returned HTTP {resp.status_code}{self._error_kind(resp)}",
                        status_code=resp.status_code,
                        attempts=attempts,
                    )
                    if resp.status_code not in RETRYABLE_STATUS:
                        raise last_error
                    try:
                        retry_after = float(resp.headers.get("retry-after", ""))
                    except ValueError:
                        retry_after = None
                if attempts <= self.max_retries:
                    delay = retry_after if retry_after is not None else 0.5 * (2 ** (attempts - 1))
                    self._sleep(min(delay, 10.0))
        assert last_error is not None
        last_error.attempts = attempts
        raise last_error

    @staticmethod
    def _error_kind(resp: httpx.Response) -> str:
        """Short machine-readable error type/code only (never the message/body)."""
        try:
            err = resp.json().get("error")
            if isinstance(err, dict):
                kind = err.get("type") or err.get("code")
                if isinstance(kind, str) and len(kind) <= 60 and kind.replace("_", "").replace("-", "").isalnum():
                    return f" ({kind})"
        except (ValueError, AttributeError):
            pass
        return ""


class OpenAICompatibleClient(_HTTPLLMClient):
    provider_name = "openai_compatible"

    def _url(self) -> str:
        return f"{self.base_url}/chat/completions"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

    def _payload(self, system: str, user: str) -> dict:
        return {
            "model": self.model,
            "temperature": 0,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }

    def _parse(self, data: dict):
        usage = data.get("usage") or {}
        return (
            data["choices"][0]["message"]["content"] or "",
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
        )


class AnthropicClient(_HTTPLLMClient):
    provider_name = "anthropic"

    def _url(self) -> str:
        return f"{self.base_url}/messages"

    def _headers(self) -> dict:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }

    def _payload(self, system: str, user: str) -> dict:
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": 0,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }

    def _parse(self, data: dict):
        usage = data.get("usage") or {}
        text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
        return text, usage.get("input_tokens"), usage.get("output_tokens")


def build_llm_client(s: Settings) -> LLMClient | None:
    """Returns None when the LLM isn't configured (the app still runs; /chat answers 503)."""
    if not (s.llm_api_key and s.llm_model):
        return None
    common = dict(
        api_key=s.llm_api_key,
        model=s.llm_model,
        timeout=s.llm_timeout_s,
        max_retries=s.llm_max_retries,
        max_tokens=s.llm_max_tokens,
    )
    if s.llm_provider == "anthropic":
        base = s.llm_base_url if "anthropic" in s.llm_base_url else "https://api.anthropic.com/v1"
        return AnthropicClient(base_url=base, **common)
    if s.llm_provider == "openai_compatible":
        return OpenAICompatibleClient(base_url=s.llm_base_url, **common)
    raise ValueError(f"Unknown LLM_PROVIDER '{s.llm_provider}'")
