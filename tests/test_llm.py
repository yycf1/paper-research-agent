"""模型协议与限流重试的离线检查。"""

import json

import httpx
import pytest
from openai import RateLimitError
from paper_agent.config import EndpointConfig


def test_anthropic_messages_text_usage_and_parallel_tools(monkeypatch):
    from paper_agent import llm
    from paper_agent.observability import CallLedger, task_observation

    calls = []

    def handle(request):
        assert str(request.url) == "https://anthropic.example/proxy/v1/messages"
        assert request.headers["x-api-key"] == "fixture-key"
        assert request.headers["anthropic-version"] == "2023-06-01"
        payload = json.loads(request.content)
        calls.append(payload)
        if len(calls) == 1:
            blocks = [{"type": "tool_use", "id": f"toolu_{i}", "name": "read_paper", "input": {"i": i}} for i in (1, 2)]
        else:
            blocks = [{"type": "text", "text": "answer"}]
        return httpx.Response(200, json={"model": "claude-fixture", "content": blocks,
                                       "usage": {"input_tokens": 10, "output_tokens": 4}})

    endpoint = EndpointConfig("https://anthropic.example/proxy/v1", "claude-fixture", "fixture-key", "anthropic")
    monkeypatch.setattr(llm, "resolve_endpoint", lambda _: endpoint)
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    messages = [{"role": "system", "content": "Use the supplied sources."}, {"role": "user", "content": "Find the results."}]
    tools = [{"type": "function", "function": {"name": "read_paper", "parameters": {"type": "object"}}}]

    ledger = CallLedger()
    with task_observation(ledger, {"llm": {}}):
        result = llm.chat_with_tools(messages, tools=tools)
        assert [json.loads(call.arguments) for call in result.tool_calls] == [{"i": 1}, {"i": 2}]
        messages.append(llm.assistant_message(result.content, result.tool_calls))
        messages.extend(llm.tool_message(call.id, {"ok": True}) for call in result.tool_calls)
        answer = llm.chat_with_tools(messages, tools=tools)
        assert answer.content == "answer"
        assert ledger.summary()["prompt"] == 20
        assert ledger.summary()["completion"] == 8

    assert calls[0]["system"] == "Use the supplied sources."
    assert calls[0]["tools"][0]["input_schema"] == {"type": "object"}
    assert [block["tool_use_id"] for block in calls[1]["messages"][-1]["content"]] == ["toolu_1", "toolu_2"]
    assert calls[1]["messages"][-1]["role"] == "user"
    assert llm.test_endpoint(base_url=endpoint.base_url, model=endpoint.model, api_key=endpoint.api_key,
                             protocol="anthropic")[0]
    assert calls[-1]["max_tokens"] == 8


class _FakeResp:
    def __init__(self, status_code=429):
        self.status_code = status_code
        self.request = type("Req", (), {})()  # openai SDK 构造异常时会读 response.request
        self.headers = {}  # 以及 response.headers.get("x-request-id")


class _FakeUsage:
    prompt_tokens = 11
    completion_tokens = 7


class _FakeMessage:
    content = "ok"


class _FakeChoice:
    message = _FakeMessage()


class _Completions:
    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.calls = 0

    def create(self, **kw):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RateLimitError("429", response=_FakeResp(), body=None)
        resp = type("R", (), {})()
        resp.choices = [_FakeChoice()]
        resp.usage = _FakeUsage()
        return resp


class _Chat:
    def __init__(self, completions):
        self.completions = completions


class _FakeClient:
    def __init__(self, completions, **kw):
        self.chat = _Chat(completions)


def test_chat_retries_on_rate_limit(monkeypatch):
    from paper_agent import llm

    completions = _Completions(fail_times=2)  # 前 2 次 429，第 3 次成功
    monkeypatch.setattr(llm, "OpenAI", lambda **kw: _FakeClient(completions))
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        llm, "resolve_endpoint",
        lambda raw: EndpointConfig("http://x", "m", "k"),
    )
    monkeypatch.setattr(llm, "load_config", lambda: {"llm": {}})

    text, usage = llm.chat([{"role": "user", "content": "hi"}])
    assert text == "ok"
    assert usage == {"prompt": 11, "completion": 7, "model": "m"}
    assert completions.calls == 3


def test_chat_gives_up_after_max_attempts(monkeypatch):
    from paper_agent import llm

    completions = _Completions(fail_times=99)
    monkeypatch.setattr(llm, "OpenAI", lambda **kw: _FakeClient(completions))
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        llm, "resolve_endpoint",
        lambda raw: EndpointConfig("http://x", "m", "k"),
    )
    monkeypatch.setattr(llm, "load_config", lambda: {"llm": {}})

    with pytest.raises(RuntimeError, match="限流"):
        llm.chat([{"role": "user", "content": "hi"}])
    assert completions.calls == llm._MAX_ATTEMPTS


def test_chat_missing_key(monkeypatch):
    from paper_agent import llm

    monkey_cfg = {"llm": {}}
    monkeypatch_set = {"api_key": ""}
    llm_module = llm
    llm_module_load = lambda: {"llm": {}}
    # 无 Key 直接报错（resolve_endpoint 返回空 api_key）
    monkeypatch.setattr(llm_module, "load_config", llm_module_load)
    monkeypatch.setattr(llm_module, "resolve_endpoint", lambda raw: type(
        "E", (), {"base_url": "http://x", "model": "m", "api_key": monkeypatch_set["api_key"]}
    )())
    with pytest.raises(RuntimeError, match="Key"):
        llm.chat([{"role": "user", "content": "hi"}], cfg=monkey_cfg)


def test_balance_exhausted_is_not_retried_as_rate_limit(monkeypatch):
    from paper_agent import llm
    calls = []
    class BalanceCompletions:
        def create(self, **kw):
            calls.append(kw)
            raise RateLimitError("balance exhausted", response=_FakeResp(),
                                 body={"error": {"code": "1113", "message": "余额不足"}})
    monkeypatch.setattr(llm, "OpenAI", lambda **kw: _FakeClient(BalanceCompletions()))
    monkeypatch.setattr(llm, "resolve_endpoint",
        lambda raw: EndpointConfig("http://x", "m", "k"))
    monkeypatch.setattr(llm.time, "sleep", lambda s: pytest.fail("余额不足不应退避重试"))
    with pytest.raises(RuntimeError, match="余额不足"):
        llm.chat([{"role": "user", "content": "hi"}], cfg={"llm": {}})
    assert len(calls) == 1
