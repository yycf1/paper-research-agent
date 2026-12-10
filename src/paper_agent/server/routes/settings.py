"""运行时设置（M17）：模型厂商 / Key 在 Web 端可配，落 data/settings.json。"""

from __future__ import annotations

import json

from fastapi import APIRouter
from pydantic import BaseModel, Field

from paper_agent.config import (
    ModelProtocol,
    PROTOCOL_KEY_FIELDS,
    load_runtime_settings,
    resolve_endpoint,
    settings_path,
)
from paper_agent.server import deps

router = APIRouter()


class SettingsPayload(BaseModel):
    """base_url/model 传空串=清空覆盖（回退 config.yaml）；api_key=None/空=保持已存 Key。

    GET 永远只回脱敏后的 Key（尾 4 位），不回显明文——密钥一旦展示过就会
    进日志/截图/缓存，界面只需让用户确认「配过了」而不是看见它。
    """

    base_url: str = Field("", max_length=300)
    model: str = Field("", max_length=120)
    api_key: str | None = Field(None, max_length=300)
    protocol: ModelProtocol | None = None
    theme: str | None = Field(None, pattern="^(dark|light)$")
    # 笔记是否参与问答检索；None = 不改这项（避免老客户端清掉已存开关）
    notes_in_retrieval: bool | None = None


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return f"{key[:4]}****{key[-4:]}"


@router.get("/settings")
def api_get_settings() -> dict:
    cfg = deps.load_config()
    ep = resolve_endpoint(cfg.get("llm", {}) or {})
    return {
        "base_url": ep.base_url,
        "model": ep.model,
        "protocol": ep.protocol,
        "api_key_masked": mask_key(ep.api_key),
        "has_key": bool(ep.api_key),
        "theme": load_runtime_settings(cfg).get("theme", "light"),
        # 默认开：没写过 settings.json 时笔记也进检索
        "notes_in_retrieval": (cfg.get("notes", {}) or {}).get("in_retrieval", True),
    }


@router.put("/settings")
def api_save_settings(req: SettingsPayload) -> dict:
    cfg = deps.load_config()
    path = settings_path(cfg)
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            data = {}  # 损坏文件直接重建
    data["base_url"] = req.base_url.strip()
    data["model"] = req.model.strip()
    protocol = req.protocol or resolve_endpoint(cfg.get("llm", {})).protocol
    if req.protocol is not None:
        data["protocol"] = req.protocol
    if req.api_key and req.api_key.strip():  # 留空=不改已存 Key
        data[PROTOCOL_KEY_FIELDS[protocol]] = req.api_key.strip()
    if req.theme in ("dark", "light"):
        data["theme"] = req.theme
    if req.notes_in_retrieval is not None:
        notes = data.get("notes") if isinstance(data.get("notes"), dict) else {}
        notes["in_retrieval"] = req.notes_in_retrieval
        data["notes"] = notes
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    ep = resolve_endpoint(deps.load_config().get("llm", {}) or {})
    return {"ok": True, "api_key_masked": mask_key(ep.api_key), "has_key": bool(ep.api_key)}


@router.post("/settings/test")
def api_test_settings(req: SettingsPayload) -> dict:
    """测试连接：优先用表单当前值（允许未保存先试），缺省回退当前生效配置。"""
    cfg = deps.load_config()
    ep = resolve_endpoint(cfg.get("llm", {}) or {})
    protocol = req.protocol or ep.protocol
    if protocol != ep.protocol:
        ep = resolve_endpoint({
            "protocol": protocol,
            "runtime_api_key": load_runtime_settings(cfg).get(PROTOCOL_KEY_FIELDS[protocol]),
        })
    ok, msg = deps.test_endpoint(
        base_url=req.base_url.strip() or ep.base_url,
        api_key=(req.api_key or "").strip() or ep.api_key,
        model=req.model.strip() or ep.model,
        protocol=protocol,
    )
    return {"ok": ok, "message": msg}
