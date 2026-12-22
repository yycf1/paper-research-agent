"""双平台模型与防过期中心（v4）：对话推理网关与向量嵌入/重排端点完全解耦。"""

from __future__ import annotations

import json
import os
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from paper_agent import llm as llm_mod
from paper_agent.config import (
    ModelProtocol,
    PROTOCOL_KEY_FIELDS,
    load_runtime_settings,
    normalize_favorite_models,
    resolve_endpoint,
    save_runtime_settings,
    settings_path,
)
from paper_agent.server import deps
from paper_agent.sources import DEFAULT_SOURCE_ENABLED, SOURCE_MODULES

router = APIRouter()


class FavoriteModel(BaseModel):
    id: str = Field(min_length=1, max_length=160)
    label: str = Field("", max_length=160)
    thinking: Literal["auto", "off", "on"] = "auto"
    status: Literal["ok", "expired", "error", "unknown"] | None = None
    last_error: str | None = None


class EmbeddingSettingsIn(BaseModel):
    base_url: str | None = Field(None, max_length=300)
    model: str | None = Field(None, max_length=160)
    api_key: str | None = Field(None, max_length=300)


class RerankerSettingsIn(BaseModel):
    enabled: bool | None = None
    base_url: str | None = Field(None, max_length=300)
    model: str | None = Field(None, max_length=160)
    api_key: str | None = Field(None, max_length=300)


class SourcesSettingsIn(BaseModel):
    openalex: bool | None = None
    semanticscholar: bool | None = None
    crossref: bool | None = None
    dblp: bool | None = None
    arxiv: bool | None = None
    huggingface: bool | None = None
    europepmc: bool | None = None
    core: bool | None = None


class SourceKeysIn(BaseModel):
    openalex: str | None = Field(None, max_length=300)
    semanticscholar: str | None = Field(None, max_length=300)
    core: str | None = Field(None, max_length=300)


class SettingsPayload(BaseModel):
    """兼容旧版平铺字段与 v4 双平台解耦配置。api_key 为空或 None 表示保持已存密钥。"""

    base_url: str | None = Field(None, max_length=300)
    model: str | None = Field(None, max_length=160)
    api_key: str | None = Field(None, max_length=300)
    protocol: ModelProtocol | None = None
    thinking: bool | None = None
    llm_models: list[FavoriteModel] | None = None
    embedding: EmbeddingSettingsIn | None = None
    reranker: RerankerSettingsIn | None = None
    sources: SourcesSettingsIn | None = None
    source_keys: SourceKeysIn | None = None
    proxy: str | None = Field(None, max_length=300)
    theme: str | None = Field(None, pattern="^(dark|light)$")
    notes_in_retrieval: bool | None = None


class ActiveModelPayload(BaseModel):
    model: str = Field(min_length=1, max_length=160)
    label: str | None = Field(None, max_length=160)
    thinking: Literal["auto", "off", "on"] | None = None


class FetchModelsPayload(BaseModel):
    base_url: str | None = Field(None, max_length=300)
    api_key: str | None = Field(None, max_length=300)
    protocol: ModelProtocol | None = None


class TestEmbeddingPayload(BaseModel):
    base_url: str | None = Field(None, max_length=300)
    model: str | None = Field(None, max_length=160)
    api_key: str | None = Field(None, max_length=300)


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return f"{key[:4]}****{key[-4:]}"


def _read_settings_dict(cfg: dict) -> dict:
    path = settings_path(cfg)
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except ValueError:
            pass
    return {}


def _build_settings_response(cfg: dict) -> dict:
    rt = load_runtime_settings(cfg)
    llm_raw = cfg.get("llm", {}) or {}
    emb_raw = cfg.get("embedding", {}) or {}
    rr_raw = cfg.get("reranker", {}) or {}
    src_raw = cfg.get("sources", {}) or {}

    ep_llm = resolve_endpoint(llm_raw, kind="llm")
    ep_emb = resolve_endpoint(emb_raw, kind="embedding")
    ep_rr = resolve_endpoint(rr_raw, kind="reranker")
    models = normalize_favorite_models(llm_raw.get("models") or rt.get("llm_models"), ep_llm.model)

    def _src_enabled(name: str) -> bool:
        val = src_raw.get(name)
        if isinstance(val, bool):
            return val
        if isinstance(val, dict) and "enabled" in val:
            return bool(val["enabled"])
        return DEFAULT_SOURCE_ENABLED.get(name, True)

    def _src_key(name: str, env_names: tuple[str, ...]) -> dict:
        raw_entry = src_raw.get(name)
        key = str(raw_entry.get("api_key") or "").strip() if isinstance(raw_entry, dict) else ""
        if not key:
            rt_keys = rt.get("source_keys")
            if isinstance(rt_keys, dict):
                key = str(rt_keys.get(name) or "").strip()
        if not key:
            for env_name in env_names:
                v = os.environ.get(env_name, "").strip()
                if v:
                    key = v
                    break
        return {"has_key": bool(key), "api_key_masked": mask_key(key)}

    return {
        # 旧版平铺兼容字段
        "base_url": ep_llm.base_url,
        "model": ep_llm.model,
        "protocol": ep_llm.protocol,
        "api_key_masked": mask_key(ep_llm.api_key),
        "has_key": bool(ep_llm.api_key),
        "theme": rt.get("theme", "light"),
        "notes_in_retrieval": (cfg.get("notes", {}) or {}).get("in_retrieval", True),
        # v4 双平台解耦结构
        "llm": {
            "base_url": ep_llm.base_url,
            "model": ep_llm.model,
            "protocol": ep_llm.protocol,
            "api_key_masked": mask_key(ep_llm.api_key),
            "has_key": bool(ep_llm.api_key),
            "thinking": bool(llm_raw.get("thinking", False)),
            "models": models,
        },
        "embedding": {
            "base_url": ep_emb.base_url,
            "model": ep_emb.model,
            "api_key_masked": mask_key(ep_emb.api_key),
            "has_key": bool(ep_emb.api_key),
        },
        "reranker": {
            "enabled": bool(rr_raw.get("enabled", True)),
            "base_url": ep_rr.base_url,
            "model": ep_rr.model,
            "api_key_masked": mask_key(ep_rr.api_key),
            "has_key": bool(ep_rr.api_key),
        },
        "sources": {name: _src_enabled(name) for name in SOURCE_MODULES},
        "source_keys": {
            "openalex": _src_key("openalex", ("OPENALEX_API_KEY",)),
            "semanticscholar": _src_key("semanticscholar", ("S2_API_KEY", "SEMANTIC_SCHOLAR_API_KEY")),
            "core": _src_key("core", ("CORE_API_KEY",)),
        },
        "proxy": cfg.get("proxy", "") or "",
    }


@router.get("/settings")
def api_get_settings() -> dict:
    return _build_settings_response(deps.load_config())


@router.put("/settings")
def api_save_settings(req: SettingsPayload) -> dict:
    cfg = deps.load_config()
    data = _read_settings_dict(cfg)

    # 1) 对话与推理网关更新（不碰 embedding 节）
    if req.base_url is not None:
        data["base_url"] = req.base_url.strip()
    if req.model is not None:
        data["model"] = req.model.strip()
    protocol = req.protocol or resolve_endpoint(cfg.get("llm", {}) or {}, kind="llm").protocol
    if req.protocol is not None:
        data["protocol"] = req.protocol
    if req.api_key and req.api_key.strip():
        data[PROTOCOL_KEY_FIELDS[protocol]] = req.api_key.strip()
    if req.llm_models is not None:
        active = (req.model if req.model is not None else data.get("model") or (cfg.get("llm") or {}).get("model") or "")
        data["llm_models"] = normalize_favorite_models(
            [m.model_dump(exclude_none=True) for m in req.llm_models],
            active,
        )
    elif req.model:
        # 切换模型时顺带将其登记进常用模型清单
        existing_models = data.get("llm_models") or (cfg.get("llm") or {}).get("models") or []
        data["llm_models"] = normalize_favorite_models(existing_models, req.model.strip())

    # 2) 向量嵌入端点独立更新（绝不被 llm 覆盖）
    if req.embedding is not None:
        emb = dict(data.get("embedding")) if isinstance(data.get("embedding"), dict) else {}
        if req.embedding.base_url is not None:
            emb["base_url"] = req.embedding.base_url.strip()
        if req.embedding.model is not None:
            emb["model"] = req.embedding.model.strip()
        if req.embedding.api_key and req.embedding.api_key.strip():
            emb["api_key"] = req.embedding.api_key.strip()
        data["embedding"] = emb

    # 3) 可选重排序端点独立更新
    if req.reranker is not None:
        rr = dict(data.get("reranker")) if isinstance(data.get("reranker"), dict) else {}
        if req.reranker.enabled is not None:
            rr["enabled"] = req.reranker.enabled
        if req.reranker.base_url is not None:
            rr["base_url"] = req.reranker.base_url.strip()
        if req.reranker.model is not None:
            rr["model"] = req.reranker.model.strip()
        if req.reranker.api_key and req.reranker.api_key.strip():
            rr["api_key"] = req.reranker.api_key.strip()
        data["reranker"] = rr

    # 4) 检索源、可选免费 API Key、代理与主题
    if req.sources is not None:
        src = dict(data.get("sources")) if isinstance(data.get("sources"), dict) else {}
        for name in SOURCE_MODULES:
            val = getattr(req.sources, name, None)
            if val is not None:
                src[name] = val
        data["sources"] = src
    if req.source_keys is not None:
        skeys = dict(data.get("source_keys")) if isinstance(data.get("source_keys"), dict) else {}
        for name in ("openalex", "semanticscholar", "core"):
            val = getattr(req.source_keys, name, None)
            if isinstance(val, str) and val.strip():
                skeys[name] = val.strip()
        data["source_keys"] = skeys
    if req.proxy is not None:
        data["proxy"] = req.proxy.strip()
    if req.theme in ("dark", "light"):
        data["theme"] = req.theme
    if req.notes_in_retrieval is not None:
        notes = dict(data.get("notes")) if isinstance(data.get("notes"), dict) else {}
        notes["in_retrieval"] = req.notes_in_retrieval
        data["notes"] = notes

    save_runtime_settings(cfg, data)
    fresh = _build_settings_response(deps.load_config())
    return {"ok": True, **fresh}


@router.patch("/settings/active-model")
def api_switch_active_model(req: ActiveModelPayload) -> dict:
    """对话框顶部快捷切换模型：毫秒级生效，自动保留在常用清单中。"""
    cfg = deps.load_config()
    data = _read_settings_dict(cfg)
    model_id = req.model.strip()
    data["model"] = model_id
    existing = normalize_favorite_models(data.get("llm_models") or (cfg.get("llm") or {}).get("models") or [], model_id)
    for item in existing:
        if item["id"] == model_id:
            if req.label:
                item["label"] = req.label.strip()
            if req.thinking:
                item["thinking"] = req.thinking
            # 切换后重置旧失效标记，待下一次请求刷新
            if item.get("status") == "expired":
                item["status"] = "unknown"
    data["llm_models"] = existing
    save_runtime_settings(cfg, data)
    fresh = _build_settings_response(deps.load_config())
    return {"ok": True, "model": fresh["model"], "models": fresh["llm"]["models"]}


@router.post("/settings/models/fetch")
def api_fetch_gateway_models(req: FetchModelsPayload) -> dict:
    """一键从对话网关 `/v1/models` 拉取可用模型清单。"""
    cfg = deps.load_config()
    ep = resolve_endpoint(cfg.get("llm", {}) or {}, kind="llm")
    protocol = req.protocol or ep.protocol
    base_url = (req.base_url or "").strip() or ep.base_url
    api_key = (req.api_key or "").strip() or ep.api_key
    ok, models, message = llm_mod.list_gateway_models(base_url=base_url, api_key=api_key, protocol=protocol)
    return {"ok": ok, "models": models, "message": message}


@router.post("/settings/test")
def api_test_settings(req: SettingsPayload) -> dict:
    """测试对话模型连接：返回结构化状态码与耗时，清晰识别模型过期/下线。"""
    cfg = deps.load_config()
    ep = resolve_endpoint(cfg.get("llm", {}) or {}, kind="llm")
    protocol = req.protocol or ep.protocol
    if protocol != ep.protocol:
        ep = resolve_endpoint({
            "protocol": protocol,
            "runtime_api_key": load_runtime_settings(cfg).get(PROTOCOL_KEY_FIELDS[protocol]),
        }, kind="llm")
    base_url = (req.base_url or "").strip() or ep.base_url
    api_key = (req.api_key or "").strip() or ep.api_key
    model = (req.model or "").strip() or ep.model

    # 若测试对 deps.test_endpoint 打了猴补丁，保持兼容
    if deps.test_endpoint is not llm_mod.test_endpoint:
        ok, msg = deps.test_endpoint(base_url=base_url, api_key=api_key, model=model, protocol=protocol)
        return {"ok": ok, "message": msg, "error_code": None if ok else "upstream_error", "latency_ms": 0}

    ok, msg, error_code, ms = llm_mod.test_endpoint_detailed(
        base_url=base_url, api_key=api_key, model=model, protocol=protocol
    )
    return {"ok": ok, "message": msg, "error_code": error_code, "latency_ms": ms}


@router.post("/settings/test-embedding")
def api_test_embedding(req: TestEmbeddingPayload) -> dict:
    """独立测试向量嵌入端点（如硅基流动 BAAI/bge-m3）。"""
    cfg = deps.load_config()
    ep = resolve_endpoint(cfg.get("embedding", {}) or {}, kind="embedding")
    ok, msg, info = llm_mod.test_embedding_endpoint(
        base_url=(req.base_url or "").strip() or ep.base_url,
        api_key=(req.api_key or "").strip() or ep.api_key,
        model=(req.model or "").strip() or ep.model,
    )
    return {"ok": ok, "message": msg, **info}
