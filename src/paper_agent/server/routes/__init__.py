"""/api 路由包：组装 PaperDesk v4 核心子路由。"""

from __future__ import annotations

from fastapi import APIRouter

from paper_agent.server.routes import (
    agent_stream,
    files,
    library,
    projects_v4,
    sessions,
    settings,
)

router = APIRouter()
router.include_router(library.router)
router.include_router(files.router)
router.include_router(sessions.router)
router.include_router(settings.router)
router.include_router(projects_v4.router)
router.include_router(agent_stream.router)
