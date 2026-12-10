"""配置加载：config.yaml 提供平台与流水线参数，API Key 从 .env 读取。

配置分三层，优先级从低到高（M17 起）：
  config.yaml   代码默认值，进 git，人工维护；
  .env          本地密钥（api_key_env 指向的环境变量），进 .gitignore；
  data/settings.json  Web 设置页写入的运行时覆盖（LLM 端点三项），
                只覆盖非空字段——load_config 每请求执行，改完即生效，
                CLI 与 Web 共用同一套生效链路，无需重启。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
ENV_PATH = PROJECT_ROOT / ".env"
ModelProtocol = Literal["openai", "anthropic"]
PROTOCOL_KEY_FIELDS = {"openai": "api_key", "anthropic": "anthropic_api_key"}
ANTHROPIC_BASE_URL = "https://api.anthropic.com"


@dataclass
class EndpointConfig:
    """模型服务端点（生成与嵌入共用结构）。"""

    base_url: str
    model: str
    api_key: str = ""
    protocol: ModelProtocol = "openai"


def settings_path(cfg: dict) -> Path:
    """运行时设置文件：随 data_dir 走（data/ 已在 .gitignore，Key 不会入库）。"""
    return PROJECT_ROOT / cfg.get("data_dir", "data") / "settings.json"


def load_runtime_settings(cfg: dict) -> dict:
    """读运行时覆盖；文件缺失/损坏一律静默回退 config.yaml，不阻断启动。"""
    try:
        return json.loads(settings_path(cfg).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}


def load_config() -> dict:
    """加载 config.yaml + .env，再叠加 data/settings.json 的非空覆盖项。"""
    load_dotenv(ENV_PATH)
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    rt = load_runtime_settings(cfg)
    if rt:
        llm = cfg.setdefault("llm", {})
        if rt.get("base_url"):
            llm["base_url"] = rt["base_url"]
        if rt.get("model"):
            llm["model"] = rt["model"]
        base_protocol = llm.get("protocol", "openai")
        protocol = rt.get("protocol")
        if protocol in ("openai", "anthropic"):
            if protocol != base_protocol:
                llm.pop("api_key_env", None)
                llm.pop("runtime_api_key", None)
                llm["base_url"] = rt.get("base_url") or (ANTHROPIC_BASE_URL if protocol == "anthropic" else "")
                llm["model"] = rt.get("model") or ""
            llm["protocol"] = protocol
        key_field = PROTOCOL_KEY_FIELDS.get(llm.get("protocol", "openai"), "api_key")
        if rt.get(key_field):
            llm["runtime_api_key"] = rt[key_field]
        # 笔记是否参与检索由设置弹窗控制，落在 settings.json 的 notes 节
        if isinstance(rt.get("notes"), dict):
            cfg["notes"] = {**(cfg.get("notes") or {}), **rt["notes"]}
    return cfg


def resolve_endpoint(raw: dict) -> EndpointConfig:
    """从配置节解析端点；Web 运行时 Key 优先，其次 api_key_env 指向的环境变量。

    runtime_api_key 仅在 llm 节出现（load_config 注入），embedding 等节不受影响。
    """
    protocol: ModelProtocol = "anthropic" if raw.get("protocol") == "anthropic" else "openai"
    env_name = raw.get("api_key_env") or ("ANTHROPIC_API_KEY" if protocol == "anthropic" else "LLM_API_KEY")
    return EndpointConfig(
        base_url=raw.get("base_url", ANTHROPIC_BASE_URL if protocol == "anthropic" else ""),
        model=raw.get("model", ""),
        api_key=raw.get("runtime_api_key") or os.environ.get(env_name, ""),
        protocol=protocol,
    )
