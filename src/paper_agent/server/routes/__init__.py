"""/api 路由包：按域拆分的子路由在此组装。

各域模块只做参数解析、状态码映射与 JSON 序列化；共享依赖与服务调用统一走
``paper_agent.server.deps``（可测性缝隙），业务逻辑在 services / agent 层。
"""

from __future__ import annotations

from fastapi import APIRouter

from paper_agent.server.routes import (
    agent,
    chat,
    discovery,
    files,
    library,
    notes,
    pipeline,
    repro,
    sessions,
    settings,
)

router = APIRouter()
router.include_router(library.router)
router.include_router(discovery.router)
router.include_router(files.router)
router.include_router(repro.router)
router.include_router(chat.router)
router.include_router(sessions.router)
router.include_router(notes.router)
router.include_router(settings.router)
router.include_router(pipeline.router)
router.include_router(agent.router)
