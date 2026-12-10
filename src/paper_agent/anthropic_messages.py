"""Adapt the workspace's conversation and tools to Anthropic Messages."""

from __future__ import annotations

import json

import httpx

from paper_agent.config import EndpointConfig


def _message_content(message: dict) -> tuple[str, list[dict]]:
    role = message["role"]
    text = message.get("content")
    if role == "tool":
        return "user", [{
            "type": "tool_result", "tool_use_id": message["tool_call_id"], "content": text or "",
        }]
    blocks = [{"type": "text", "text": text}] if text else []
    for call in message.get("tool_calls") or []:
        function = call["function"]
        blocks.append({
            "type": "tool_use", "id": call["id"], "name": function["name"],
            "input": json.loads(function["arguments"] or "{}"),
        })
    return role, blocks


def messages_request(
    endpoint: EndpointConfig, messages: list[dict], *, max_tokens: int, timeout: float,
    tools: list[dict] | None = None, tool_choice: str | None = None,
) -> dict:
    turns: list[dict] = []
    system_parts: list[str] = []
    for message in messages:
        if message["role"] in ("system", "developer"):
            if message.get("content"):
                system_parts.append(message["content"])
            continue
        role, blocks = _message_content(message)
        if not blocks:
            continue
        # Anthropic expects all results from one assistant turn in a single user message.
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})
    payload = {"model": endpoint.model, "max_tokens": max_tokens, "messages": turns}
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)
    if tools:
        functions = [entry["function"] for entry in tools]
        payload["tools"] = [
            {"name": tool["name"], "description": tool.get("description", ""),
             "input_schema": tool.get("parameters") or {"type": "object"}}
            for tool in functions
        ]
        if tool_choice:
            payload["tool_choice"] = {"type": "any" if tool_choice == "required" else tool_choice}

    base = httpx.URL(endpoint.base_url)
    path = base.path.rstrip("/")
    if not path.endswith("/messages"):
        path += "/messages" if path.endswith("/v1") else "/v1/messages"
    with httpx.Client(timeout=timeout) as client:
        response = client.post(base.copy_with(path=path), json=payload, headers={
            "x-api-key": endpoint.api_key, "anthropic-version": "2023-06-01",
        })
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        raise ValueError("响应缺少 Anthropic Messages 的 content 列表")
    return result
