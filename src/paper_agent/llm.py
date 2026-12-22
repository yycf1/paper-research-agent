"""LLM 客户端：OpenAI Chat Completions 与 Anthropic Messages。

extraction 与 rag/qa 共用；返回 (文本, token用量)，方便记账。
免费档限流（如智谱 429/1305）是常态，chat 内置指数退避重试。

M14 起 agent loop 需要原生 function calling：chat_with_tools 返回完整的
AssistantMessage（含 tool_calls），chat 退化为它的一层文本包装——两者共享
同一套限流重试核心 _complete。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

import httpx
from openai import APIStatusError, OpenAI, RateLimitError

from paper_agent.anthropic_messages import messages_request
from paper_agent.config import EndpointConfig, ModelProtocol, load_config, resolve_endpoint
from paper_agent.observability import task_config, normalize_usage
from paper_agent.provider_calls import provider_call

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)

_MAX_ATTEMPTS = 4
_BACKOFF_SECONDS = (10, 20, 40)

# 会话级自适应缓存：记录不支持 thinking/stream_options 的 (base_url, model) 组合，避免重复 400
_NO_THINKING_EXTRA: set[tuple[str, str]] = set()
_NO_STREAM_OPTIONS: set[tuple[str, str]] = set()


class ModelResponseError(RuntimeError):
    """The endpoint returned a response outside the chat completion protocol."""


class ModelAccessError(RuntimeError):
    """结构化模型不可用异常：明确区分模型过期/下线、余额不足、鉴权失败与工具不兼容，彻底杜绝静默降级。"""

    def __init__(self, code: str, model: str, user_message: str, raw_error: str = ""):
        super().__init__(user_message)
        self.code = code
        self.model = model
        self.user_message = user_message
        self.raw_error = raw_error[:500]


def classify_llm_error(exc: Exception, model: str) -> ModelAccessError:
    """将上游 LLM SDK / HTTP 异常分类为可操作的前端提示与故障码。"""
    if isinstance(exc, ModelAccessError):
        return exc
    status = getattr(exc, "status_code", None)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    body = getattr(exc, "body", None)
    body_text = json.dumps(body, ensure_ascii=False) if isinstance(body, (dict, list)) else str(body or "")
    raw = f"{type(exc).__name__}: {exc} {body_text}".strip()
    low = raw.lower()

    if (
        "1113" in low
        or "insufficient_quota" in low
        or "arrearage" in low
        or "余额不足" in raw
        or "quota" in low and ("exceed" in low or "exhaust" in low or "insufficient" in low)
    ):
        return ModelAccessError(
            "insufficient_quota",
            model,
            f"模型 `{model}` 账户额度不足或已耗尽，请切换备用模型或检查账户余额。",
            raw,
        )

    if status in (401, 403) or "invalid_api_key" in low or "incorrect api key" in low or "unauthorized" in low:
        return ModelAccessError(
            "auth_failed",
            model,
            f"模型接口鉴权失败（HTTP {status or 401}），请检查对话网关的 API Key 是否正确或已过期。",
            raw,
        )

    if (
        status == 404
        or "model_not_found" in low
        or "model not found" in low
        or "does not exist" in low
        or "not exist" in low
        or "deprecated" in low
        or "no longer available" in low
        or "已下线" in raw
        or "模型不存在" in raw
        or "unsupported model" in low
        or "invalid model" in low
    ):
        return ModelAccessError(
            "model_expired",
            model,
            f"模型 `{model}` 已失效、下线或当前网关不支持该模型名，请一键切换至其他可用模型。",
            raw,
        )

    if status == 400 and any(k in low for k in ("tool", "function", "tool_choice")) and any(
        k in low for k in ("not support", "unsupported", "invalid", "not allowed", "不支持")
    ):
        return ModelAccessError(
            "tools_unsupported",
            model,
            f"模型 `{model}` 当前不支持 Function Calling 工具调用，建议切换至支持工具调用的模型（如 qwen-plus / qwen-max / glm-4.5 等）。",
            raw,
        )

    if status == 429 or isinstance(exc, RateLimitError) or "rate limit" in low or "限流" in raw:
        return ModelAccessError(
            "rate_limited",
            model,
            f"模型 `{model}` 当前触发平台限流（HTTP 429），请稍后重试或一键切换备用模型。",
            raw,
        )

    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, TimeoutError, ConnectionError)) or "timed out" in low or "connection" in low:
        return ModelAccessError(
            "network_error",
            model,
            f"无法连接模型网关或请求超时（模型 `{model}`），请检查 Base URL 与网络连通性。",
            raw,
        )

    return ModelAccessError(
        "upstream_error",
        model,
        f"模型 `{model}` 调用失败（{type(exc).__name__}）：{str(exc)[:180]}",
        raw,
    )


def _thinking_extra_body(base_url: str, model: str, thinking: bool | None) -> dict | None:
    """自适应不同网关的思考开关参数（千问/百炼/硅基流动 vs 智谱/GLM）。"""
    if thinking is None:
        return None
    key = (base_url.rstrip("/"), model)
    if key in _NO_THINKING_EXTRA:
        return None
    low_url = base_url.lower()
    low_model = model.lower()
    if any(host in low_url for host in ("siliconflow", "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "dashscope-us.aliyuncs.com")):
        return {"enable_thinking": bool(thinking)}
    if any(hint in low_url or hint in low_model for hint in ("bigmodel", "zhipu", "glm")):
        return {"thinking": {"type": "enabled" if thinking else "disabled"}}
    # 聚合网关上的 qwen3 / deepseek-r1 等混合思考模型
    if any(hint in low_model for hint in ("qwen3", "qwen-3", "deepseek-r1", "qwq")):
        return {"enable_thinking": bool(thinking)}
    return None


def _is_extra_param_rejected(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status != 400:
        return False
    low = f"{exc} {getattr(exc, 'body', '')}".lower()
    return any(k in low for k in ("enable_thinking", "thinking", "extra_body", "unknown field", "unrecognized", "additional properties"))


def _is_stream_options_rejected(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status != 400:
        return False
    low = f"{exc} {getattr(exc, 'body', '')}".lower()
    return "stream_options" in low or "include_usage" in low


@dataclass
class ToolCall:
    """模型发起的一次工具调用（OpenAI tool_calls 的扁平化）。

    arguments 保留模型返回的原始 JSON 字符串：解析交给执行器，
    解析失败也能作为 fatal 反馈回模型让它自行纠正。
    """

    id: str
    name: str
    arguments: str


@dataclass
class ChatResponse:
    """一次补全的完整结果：文本、工具调用与用量。"""

    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


def _complete(
    messages: list[dict],
    *,
    max_tokens: int,
    temperature: float,
    cfg: dict | None,
    thinking: bool | None,
    tools: list[dict] | None = None,
    tool_choice: str | None = None,
    timeout: float = 180,
    retry: bool = True,
) -> ChatResponse:
    """限流退避重试的补全核心（chat / chat_with_tools 共用）。"""
    cfg = cfg or task_config() or load_config()
    if thinking is None:
        thinking = cfg.get("llm", {}).get("thinking")
    ep = resolve_endpoint(cfg["llm"])
    if not ep.api_key:
        raise RuntimeError("未配置 LLM API Key：请复制 .env.example 为 .env 并填入 Key")
    if ep.protocol == "anthropic":
        result = provider_call(
            lambda: messages_request(ep, messages, max_tokens=max_tokens, timeout=timeout, tools=tools, tool_choice=tool_choice),
            model=ep.model, usage_of=lambda r: r.get("usage", {}), attempts=3 if retry else 1,
        )
        text = "".join(block["text"] for block in result["content"] if block["type"] == "text")
        calls = [
            ToolCall(id=block["id"], name=block["name"], arguments=json.dumps(block["input"], ensure_ascii=False))
            for block in result["content"] if block["type"] == "tool_use"
        ]
        usage = {key: value for key, value in normalize_usage(result.get("usage")).items() if key != "total"}
        return ChatResponse(content=text or None, tool_calls=calls, usage={**usage, "model": ep.model})
    client = OpenAI(base_url=ep.base_url, api_key=ep.api_key, timeout=timeout, max_retries=0)
    extra: dict = {}
    tb = _thinking_extra_body(ep.base_url, ep.model, thinking)
    if tb is not None:
        extra["extra_body"] = tb
    if tools:
        extra["tools"] = tools
        if tool_choice:
            extra["tool_choice"] = tool_choice

    def request():
        try:
            response = client.chat.completions.create(
                model=ep.model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
                **extra,
            )
        except Exception as exc:
            if "extra_body" in extra and _is_extra_param_rejected(exc):
                _NO_THINKING_EXTRA.add((ep.base_url.rstrip("/"), ep.model))
                extra.pop("extra_body", None)
                response = client.chat.completions.create(
                    model=ep.model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    **extra,
                )
            else:
                raise
        if not getattr(response, "choices", None):
            raise ModelResponseError("模型接口未返回有效的对话响应，请检查设置中的 Base URL。")
        return response

    attempts = _MAX_ATTEMPTS if retry else 1
    last_exc: RateLimitError | None = None
    for attempt in range(attempts):
        try:
            resp = provider_call(request, model=ep.model, retry_rate_limit=False, attempts=3 if retry else 1)
            usage = resp.usage
            usage_dict = {k: v for k, v in normalize_usage(usage).items() if k != 'total'}
            usage_dict['model'] = ep.model
            msg = resp.choices[0].message
            raw_calls = getattr(msg, "tool_calls", None) or []
            tool_calls = [
                ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments or "")
                for tc in raw_calls
            ]
            return ChatResponse(content=getattr(msg, "content", None), tool_calls=tool_calls, usage=usage_dict)
        except RateLimitError as exc:
            body = exc.body if isinstance(exc.body, dict) else {}
            error = body.get("error", body)
            error = error if isinstance(error, dict) else {}
            code = str(error.get("code", ""))
            message = str(error.get("message", ""))
            if code == "1113" or "余额不足" in message or "insufficient_quota" in (code, error.get("type")):
                raise RuntimeError("模型账户余额不足或无可用额度：请在设置中切换可用模型或补充额度。") from exc
            last_exc = exc
            if attempt < attempts - 1:
                wait = _BACKOFF_SECONDS[min(attempt, len(_BACKOFF_SECONDS) - 1)]
                time.sleep(wait)
    raise RuntimeError(
        f"LLM 被限流（调用 {attempts} 次）：{last_exc}"
    ) from last_exc


def chat(
    messages: list[dict],
    *,
    max_tokens: int = 4096,
    temperature: float = 0.2,
    cfg: dict | None = None,
    thinking: bool | None = None,
    timeout: float = 180,
    retry: bool = True,
) -> tuple[str, dict]:
    """一次对话补全，限流时自动退避重试。返回 (回复文本, {"prompt": n, "completion": n, "model": name})。

    thinking：GLM 等混合推理模型的思考开关。None=平台默认（适合提取/报告等复杂任务）；
    False=禁用思考——意图分类、查询优化等简单任务必须禁用，否则思考 tokens 会
    吃光 max_tokens 导致 content 为空（M5 实测踩坑）。
    """
    resp = _complete(
        messages, max_tokens=max_tokens, temperature=temperature, cfg=cfg, thinking=thinking, timeout=timeout, retry=retry
    )
    return (resp.content or "", resp.usage)


def chat_nonempty(
    messages: list[dict],
    *,
    max_tokens: int,
    temperature: float = 0.2,
    chat_fn=chat,
) -> tuple[str, dict]:
    """空回复按预算阶梯重问：base → ×4 → ×8，逐级禁思考，任一级非空即停。

    空回复的根因（M9 实测）：GLM 混合推理模型的思考 tokens 吃满 max_tokens。
    M32 复测补充：部分 OpenAI 兼容网关忽略一切禁思考参数（thinking/
    enable_thinking/chat_template_kwargs 实测均无效），思考长度随任务复杂度
    无界增长——36k 字符分段实测 4.5k~8k+ tokens 且有波动，单级预算放大是
    赌博。额外 token 只在低档已失败时才花，行为正常的端点首呼即成功、
    零额外成本。报告（Markdown）与实验提取（JSON）共用此兜底。
    返回的 reply 仍可能为空，由调用方决定报错方式。
    """
    reply, usage = chat_fn(messages, max_tokens=max_tokens, temperature=temperature)
    for multiplier in (4, 8):
        if reply.strip():
            break
        reply2, usage2 = chat_fn(
            messages, max_tokens=max_tokens * multiplier, temperature=temperature, thinking=False
        )
        usage = {
            "prompt": usage.get("prompt", 0) + usage2.get("prompt", 0),
            "completion": usage.get("completion", 0) + usage2.get("completion", 0),
            "model": usage2.get("model") or usage.get("model"),
        }
        reply = reply2
    return reply, usage


def chat_with_tools(
    messages: list[dict],
    *,
    tools: list[dict],
    tool_choice: str = "auto",
    max_tokens: int = 4096,
    temperature: float = 0.2,
    cfg: dict | None = None,
    thinking: bool | None = False,
    timeout: float = 180,
    retry: bool = True,
) -> ChatResponse:
    """带工具注册表的补全：返回完整 ChatResponse（含 tool_calls）。

    thinking 默认 False：循环中的「选工具、填参数」是简单任务，M5 实测
    思考模式会吃光 max_tokens 导致 tool_calls/content 为空。
    """
    return _complete(
        messages,
        max_tokens=max_tokens,
        temperature=temperature,
        cfg=cfg,
        thinking=thinking,
        tools=tools,
        tool_choice=tool_choice,
        timeout=timeout,
        retry=retry,
    )


def stream_chat_with_tools(
    messages: list[dict],
    *,
    tools: list[dict] | None = None,
    tool_choice: str = "auto",
    max_tokens: int = 4096,
    temperature: float = 0.2,
    cfg: dict | None = None,
    model_override: str | None = None,
    thinking: bool | None = None,
    timeout: float = 120,
) -> Iterator[dict]:
    """原生流式对话与 Function Calling：实时 yield thinking/content 增量，收尾 yield complete(ChatResponse)。

    任何模型失效、额度不足、鉴权失败均直接抛出 ModelAccessError，绝不静默降级。
    """
    cfg = cfg or task_config() or load_config()
    llm_cfg = dict(cfg.get("llm") or {})
    if model_override and model_override.strip():
        llm_cfg["model"] = model_override.strip()
    if thinking is None:
        # 查找该模型在常用清单中是否配置了专属 thinking 策略
        models_meta = llm_cfg.get("models") or []
        m_pref = next(
            (m.get("thinking") for m in models_meta if isinstance(m, dict) and m.get("id") == llm_cfg.get("model")),
            "auto",
        )
        if m_pref == "off":
            thinking = False
        elif m_pref == "on":
            thinking = True
        else:
            thinking = llm_cfg.get("thinking")
    ep = resolve_endpoint(llm_cfg, kind="llm")
    if not ep.api_key:
        raise ModelAccessError("auth_failed", ep.model or "未配置", "未配置对话网关 API Key，请先在「模型设置」中填写。")
    if not ep.model:
        raise ModelAccessError("model_expired", "未配置", "未选择对话模型，请在模型设置或顶部下拉框中指定模型。")

    # Anthropic 协议平滑回退到同步补全并一次性吐出流事件
    if ep.protocol == "anthropic":
        try:
            result = messages_request(
                ep, messages, max_tokens=max_tokens, timeout=timeout, tools=tools, tool_choice=tool_choice if tools else None
            )
            text = "".join(block["text"] for block in result["content"] if block["type"] == "text")
            calls = [
                ToolCall(id=block["id"], name=block["name"], arguments=json.dumps(block["input"], ensure_ascii=False))
                for block in result["content"]
                if block["type"] == "tool_use"
            ]
            usage = {key: value for key, value in normalize_usage(result.get("usage")).items() if key != "total"}
            if text:
                yield {"type": "content", "delta": text}
            yield {
                "type": "complete",
                "response": ChatResponse(content=text or None, tool_calls=calls, usage={**usage, "model": ep.model}),
            }
            return
        except Exception as exc:
            raise classify_llm_error(exc, ep.model) from exc

    client = OpenAI(base_url=ep.base_url, api_key=ep.api_key, timeout=timeout, max_retries=0)
    extra: dict = {"stream": True}
    cache_key = (ep.base_url.rstrip("/"), ep.model)
    if cache_key not in _NO_STREAM_OPTIONS:
        extra["stream_options"] = {"include_usage": True}
    tb = _thinking_extra_body(ep.base_url, ep.model, thinking)
    if tb is not None:
        extra["extra_body"] = tb
    if tools:
        extra["tools"] = tools
        if tool_choice:
            extra["tool_choice"] = tool_choice

    def _open_stream():
        for _ in range(3):
            try:
                return client.chat.completions.create(
                    model=ep.model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    **extra,
                )
            except Exception as exc:
                if "extra_body" in extra and _is_extra_param_rejected(exc):
                    _NO_THINKING_EXTRA.add(cache_key)
                    extra.pop("extra_body", None)
                    continue
                if "stream_options" in extra and _is_stream_options_rejected(exc):
                    _NO_STREAM_OPTIONS.add(cache_key)
                    extra.pop("stream_options", None)
                    continue
                raise classify_llm_error(exc, ep.model) from exc
        raise ModelAccessError("upstream_error", ep.model, f"模型 `{ep.model}` 无法建立流式连接。")

    stream = _open_stream()
    content_parts: list[str] = []
    tool_acc: dict[int, dict[str, str]] = {}
    usage_dict: dict = {"prompt": 0, "completion": 0, "model": ep.model}

    try:
        for chunk in stream:
            if getattr(chunk, "usage", None):
                u = normalize_usage(chunk.usage)
                usage_dict = {k: v for k, v in u.items() if k != "total"}
                usage_dict["model"] = ep.model
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            if delta is None:
                continue
            reasoning = getattr(delta, "reasoning_content", None)
            if reasoning:
                yield {"type": "thinking", "delta": reasoning}
            text_delta = getattr(delta, "content", None)
            if text_delta:
                content_parts.append(text_delta)
                yield {"type": "content", "delta": text_delta}
            raw_tcs = getattr(delta, "tool_calls", None) or []
            for tc in raw_tcs:
                idx = getattr(tc, "index", 0) or 0
                slot = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if getattr(tc, "id", None):
                    slot["id"] = tc.id
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        slot["name"] += fn.name
                    if getattr(fn, "arguments", None):
                        slot["arguments"] += fn.arguments
    except ModelAccessError:
        raise
    except Exception as exc:
        raise classify_llm_error(exc, ep.model) from exc

    tool_calls = [
        ToolCall(
            id=slot["id"] or f"call_{i}",
            name=slot["name"],
            arguments=slot["arguments"] or "{}",
        )
        for i, (_, slot) in enumerate(sorted(tool_acc.items()))
        if slot["name"]
    ]
    full_content = "".join(content_parts)
    yield {
        "type": "complete",
        "response": ChatResponse(content=full_content or None, tool_calls=tool_calls, usage=usage_dict),
    }


def list_gateway_models(*, base_url: str, api_key: str, protocol: ModelProtocol = "openai") -> tuple[bool, list[str], str]:
    """一键从对话网关 `/v1/models` 拉取可用模型清单。"""
    if not (base_url and api_key):
        return False, [], "请先填写对话网关 Base URL 与 API Key"
    if protocol == "anthropic":
        return True, ["claude-sonnet-4-20250514", "claude-3-7-sonnet-20250219", "claude-3-5-haiku-20241022"], "已返回 Anthropic 常用模型清单"
    try:
        client = OpenAI(base_url=base_url, api_key=api_key, timeout=15, max_retries=0)
        resp = client.models.list()
        ids = sorted({m.id for m in getattr(resp, "data", []) if getattr(m, "id", "")})
        if not ids:
            return False, [], "网关返回了空的模型列表，请手动添加模型名"
        return True, ids, f"已从网关拉取 {len(ids)} 个可用模型"
    except Exception as exc:
        err = classify_llm_error(exc, "models")
        return False, [], err.user_message


def test_embedding_endpoint(*, base_url: str, api_key: str, model: str) -> tuple[bool, str, dict]:
    """独立测试硅基流动 / Embedding 端点连通性与向量维度。"""
    if not (base_url and api_key and model):
        return False, "Embedding Base URL、API Key、模型名均不能为空", {}
    try:
        t0 = time.monotonic()
        client = OpenAI(base_url=base_url, api_key=api_key, timeout=20, max_retries=0)
        resp = client.embeddings.create(model=model, input=["Academic literature retrieval connectivity check."])
        ms = int((time.monotonic() - t0) * 1000)
        vec = resp.data[0].embedding if getattr(resp, "data", None) else []
        if not vec:
            return False, "嵌入接口未返回有效向量，请检查 Base URL 与模型名", {"latency_ms": ms}
        return True, f"嵌入端点连通正常（{ms} ms · {model} · {len(vec)} 维向量）", {"latency_ms": ms, "dimension": len(vec)}
    except Exception as exc:
        err = classify_llm_error(exc, model)
        return False, err.user_message, {"error_code": err.code}


def test_endpoint_detailed(
    *, base_url: str, api_key: str, model: str, protocol: ModelProtocol = "openai"
) -> tuple[bool, str, str | None, int]:
    """带故障码与耗时的模型测试连接：能明确识别模型下线/过期与鉴权失败。"""
    if not (base_url and api_key and model):
        return False, "Base URL、API Key、模型名均不能为空", "missing_config", 0
    messages = [{"role": "user", "content": "ping"}]
    t0 = time.monotonic()
    try:
        if protocol == "anthropic":
            ep = EndpointConfig(base_url, model, api_key, protocol)
            result = messages_request(ep, messages, max_tokens=8, timeout=20)
            name = result.get("model") or model
        else:
            client = OpenAI(base_url=base_url, api_key=api_key, timeout=20, max_retries=0)
            resp = client.chat.completions.create(model=model, messages=messages, max_tokens=8, temperature=0)
            if not getattr(resp, "choices", None):
                return False, "模型接口未返回有效的对话响应，请检查设置中的 Base URL。", "invalid_response", int((time.monotonic() - t0) * 1000)
            name = getattr(resp, "model", None) or model
        ms = int((time.monotonic() - t0) * 1000)
        return True, f"连通正常（{ms} ms，模型 {name}）", None, ms
    except httpx.HTTPStatusError as exc:
        ms = int((time.monotonic() - t0) * 1000)
        return False, f"Anthropic Messages 请求失败（HTTP {exc.response.status_code}）", "upstream_error", ms
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        err = classify_llm_error(exc, model)
        return False, err.user_message, err.code, ms


def test_endpoint(*, base_url: str, api_key: str, model: str, protocol: ModelProtocol = "openai") -> tuple[bool, str]:
    """设置页「测试连接」：兼容旧签名返回 (ok, message)。"""
    ok, msg, _, _ = test_endpoint_detailed(base_url=base_url, api_key=api_key, model=model, protocol=protocol)
    return ok, msg


def assistant_message(content: str | None, tool_calls: list[ToolCall]) -> dict:
    """构造可回传的 assistant 消息：声明了 tool_calls 的轮次必须原样进上下文，
    后续 tool 结果消息才能通过 tool_call_id 与调用一一配对。"""
    msg: dict = {"role": "assistant", "content": content or ""}
    if tool_calls:
        msg["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.arguments},
            }
            for tc in tool_calls
        ]
    return msg


def tool_message(call_id: str, payload: dict, *, max_chars: int = 4000) -> dict:
    """工具结果 → role=tool 消息；序列化失败兜底 repr，超长截断保护上下文。"""
    try:
        text = json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        text = repr(payload)
    if len(text) > max_chars:
        text = text[:max_chars] + f"…（已截断，原始长度 {len(text)} 字符）"
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def parse_json_reply(text: str) -> dict:
    """解析 LLM 回复中的 JSON 对象：剥代码围栏，兜底截取首个 { 到最后一个 }。"""
    fenced = _JSON_FENCE_RE.match(text.strip())
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError(f"回复中不含 JSON 对象：{text[:200]!r}")
        return json.loads(text[start : end + 1])
