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
        data = json.loads(settings_path(cfg).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def save_runtime_settings(cfg: dict, data: dict) -> Path:
    """写入 data/settings.json（原子覆盖目录自动创建）。"""
    path = settings_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def normalize_favorite_models(raw_models: object, active_model: str = "") -> list[dict]:
    """规范化常用模型清单，确保当前激活模型始终在列表中且无重复。"""
    out: list[dict] = []
    seen: set[str] = set()
    items = raw_models if isinstance(raw_models, list) else []
    for item in items:
        if isinstance(item, str):
            mid = item.strip()
            entry = {"id": mid, "label": mid, "thinking": "auto"}
        elif isinstance(item, dict):
            mid = str(item.get("id") or "").strip()
            thinking = item.get("thinking")
            if thinking not in ("auto", "off", "on"):
                thinking = "auto"
            entry = {
                "id": mid,
                "label": str(item.get("label") or mid).strip() or mid,
                "thinking": thinking,
            }
            if item.get("status") in ("ok", "expired", "error", "unknown"):
                entry["status"] = item["status"]
            if item.get("last_error"):
                entry["last_error"] = str(item["last_error"])[:200]
        else:
            continue
        if mid and mid not in seen:
            seen.add(mid)
            out.append(entry)
    active = (active_model or "").strip()
    if active and active not in seen:
        out.insert(0, {"id": active, "label": active, "thinking": "auto"})
    return out


def load_config() -> dict:
    """加载 config.yaml + .env，再叠加 data/settings.json 的双平台独立覆盖项。"""
    load_dotenv(ENV_PATH)
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    rt = load_runtime_settings(cfg)
    if rt:
        # 1) 对话与推理网关（llm）独立覆盖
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
        if isinstance(rt.get("llm_models"), list):
            llm["models"] = normalize_favorite_models(rt["llm_models"], llm.get("model", ""))

        # 2) 向量嵌入端点（embedding）完全独立解耦，不与 llm 互相覆盖
        rt_emb = rt.get("embedding")
        if isinstance(rt_emb, dict):
            emb = cfg.setdefault("embedding", {})
            if rt_emb.get("base_url"):
                emb["base_url"] = str(rt_emb["base_url"]).strip()
            if rt_emb.get("model"):
                emb["model"] = str(rt_emb["model"]).strip()
            if rt_emb.get("api_key"):
                emb["runtime_api_key"] = str(rt_emb["api_key"]).strip()

        # 3) 可选重排序端点（reranker）：可独立配置，同 host 未单独填 Key 时自动复用 embedding Key
        rt_rerank = rt.get("reranker")
        if isinstance(rt_rerank, dict):
            rr = cfg.setdefault("reranker", {})
            if "enabled" in rt_rerank and rt_rerank["enabled"] is not None:
                rr["enabled"] = bool(rt_rerank["enabled"])
            if rt_rerank.get("base_url"):
                rr["base_url"] = str(rt_rerank["base_url"]).strip()
            if rt_rerank.get("model"):
                rr["model"] = str(rt_rerank["model"]).strip()
            if rt_rerank.get("api_key"):
                rr["runtime_api_key"] = str(rt_rerank["api_key"]).strip()

        emb_cfg = cfg.get("embedding") or {}
        rr_cfg = cfg.get("reranker") or {}
        if (
            emb_cfg.get("runtime_api_key")
            and not rr_cfg.get("runtime_api_key")
            and (rr_cfg.get("base_url") or "").rstrip("/") == (emb_cfg.get("base_url") or "").rstrip("/")
        ):
            rr_cfg["runtime_api_key"] = emb_cfg["runtime_api_key"]

        # 4) 检索源、可选学术源免费 Key 与代理覆盖
        all_source_names = (
            "openalex",
            "semanticscholar",
            "crossref",
            "dblp",
            "arxiv",
            "huggingface",
            "europepmc",
            "core",
        )
        if isinstance(rt.get("sources"), dict):
            sources = cfg.setdefault("sources", {})
            for name in all_source_names:
                if name in rt["sources"] and isinstance(rt["sources"][name], bool):
                    sources.setdefault(name, {})["enabled"] = rt["sources"][name]
        if isinstance(rt.get("source_keys"), dict):
            sources = cfg.setdefault("sources", {})
            for name in ("openalex", "semanticscholar", "core"):
                val = rt["source_keys"].get(name)
                if isinstance(val, str) and val.strip():
                    sources.setdefault(name, {})["api_key"] = val.strip()
        if isinstance(rt.get("proxy"), str):
            cfg["proxy"] = rt["proxy"].strip()

        # 5) 笔记是否参与检索由设置控制
        if isinstance(rt.get("notes"), dict):
            cfg["notes"] = {**(cfg.get("notes") or {}), **rt["notes"]}

    # 确保 llm.models 始终规范化
    llm_sec = cfg.setdefault("llm", {})
    llm_sec["models"] = normalize_favorite_models(llm_sec.get("models"), llm_sec.get("model", ""))
    return cfg


def resolve_endpoint(raw: dict, *, kind: str = "llm") -> EndpointConfig:
    """从配置节解析端点；Web 运行时 Key 优先，其次环境变量。

    llm / embedding / reranker 各自拥有独立 runtime_api_key，互不覆盖。
    """
    protocol: ModelProtocol = "anthropic" if raw.get("protocol") == "anthropic" else "openai"
    env_name = raw.get("api_key_env") or ("ANTHROPIC_API_KEY" if protocol == "anthropic" else "LLM_API_KEY")
    api_key = raw.get("runtime_api_key") or ""
    if not api_key and kind in ("embedding", "reranker"):
        api_key = os.environ.get("EMBEDDING_API_KEY", "") or os.environ.get("SILICONFLOW_API_KEY", "")
    if not api_key:
        api_key = os.environ.get(env_name, "")
    return EndpointConfig(
        base_url=raw.get("base_url", ANTHROPIC_BASE_URL if protocol == "anthropic" else ""),
        model=raw.get("model", ""),
        api_key=api_key,
        protocol=protocol,
    )
