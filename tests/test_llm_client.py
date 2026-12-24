import httpx
import pytest

from app.llm import AnthropicClient, LLMError, OpenAICompatibleClient

KEY = "sk-super-secret-key-123"


def make(handler, cls=OpenAICompatibleClient, **kw):
    return cls(api_key=KEY, model="m1", base_url="https://api.test/v1", timeout=5, max_retries=2,
               max_tokens=100, transport=httpx.MockTransport(handler), sleep=lambda s: None, **kw)


def ok_openai(request):
    return httpx.Response(200, json={"choices": [{"message": {"content": "hi [1]"}}],
                                     "usage": {"prompt_tokens": 7, "completion_tokens": 3}})


def test_openai_success_and_request_shape():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["url"] = str(request.url)
        return ok_openai(request)

    r = make(handler).complete("sys", "usr")
    assert (r.text, r.prompt_tokens, r.completion_tokens, r.attempts) == ("hi [1]", 7, 3, 1)
    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["url"] == "https://api.test/v1/chat/completions"


def test_retries_on_429_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else ok_openai(request)

    r = make(handler).complete("s", "u")
    assert r.attempts == 3 and calls["n"] == 3


def test_gives_up_after_bounded_retries():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503)

    with pytest.raises(LLMError) as e:
        make(handler).complete("s", "u")
    assert calls["n"] == 3 and e.value.attempts == 3 and e.value.status_code == 503


def test_no_retry_on_client_error_and_key_never_in_message():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(401, json={"error": {"type": "invalid_request_error",
                                                   "message": f"Incorrect API key provided: {KEY}"}})

    with pytest.raises(LLMError) as e:
        make(handler).complete("s", "u")
    assert calls["n"] == 1
    assert KEY not in str(e.value) and "invalid_request_error" in str(e.value)


def test_timeouts_are_retried_then_reported():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMError) as e:
        make(handler).complete("s", "u")
    assert e.value.attempts == 3


def test_malformed_response_is_an_error():
    with pytest.raises(LLMError):
        make(lambda r: httpx.Response(200, json={"unexpected": True})).complete("s", "u")


def test_anthropic_shape_and_parsing():
    seen = {}

    def handler(request):
        seen["key"] = request.headers["x-api-key"]
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ok [1]"}],
                                         "usage": {"input_tokens": 9, "output_tokens": 2}})

    c = AnthropicClient(api_key=KEY, model="m1", base_url="https://api.anthropic.com/v1", transport=httpx.MockTransport(handler),
                        sleep=lambda s: None)
    r = c.complete("be nice", "hello")
    assert (r.text, r.prompt_tokens, r.completion_tokens) == ("ok [1]", 9, 2)
    assert seen["key"] == KEY
    assert '"system":"be nice"' in seen["body"].replace('": "', '":"')


def test_client_repr_hides_key():
    assert KEY not in repr(make(ok_openai))
