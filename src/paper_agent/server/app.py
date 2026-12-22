"""FastAPI 应用工厂：挂载 /api 路由与前端静态产物。"""

from __future__ import annotations

import mimetypes

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from paper_agent import __version__
from paper_agent.config import PROJECT_ROOT
from paper_agent.server import auth

# Windows 注册表常缺少 .mjs 或将 .js 误标为 text/plain，导致 PDF.js ES Module Worker 被浏览器 MIME 拦截
mimetypes.init()
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("application/javascript", ".js")

# 测试与离线契约脚本可以关掉鉴权；默认开启，生产不可依赖环境变量误关
_REQUIRE_AUTH = True


def create_app(*, require_auth: bool | None = None) -> FastAPI:
    app = FastAPI(
        title="个人文献库智能体 API",
        version=__version__,
        description="个人文献库智能体：多源检索、文献入库、可溯源问答与跨论文对比",
    )
    guard_on = _REQUIRE_AUTH if require_auth is None else require_auth
    app.state.auth_required = guard_on

    from paper_agent.server import routes

    app.include_router(auth.router, prefix="/api/auth")
    app.include_router(routes.router, prefix="/api")

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "version": __version__}

    @app.api_route(
        "/api/{_unknown:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    def api_not_found(_unknown: str):
        return JSONResponse({"detail": "接口不存在，若刚更新过后端代码请先重启服务"}, status_code=404)

    if guard_on:
        @app.middleware("http")
        async def require_login(request: Request, call_next):
            """除登录、健康检查与静态资源外，/api 一律要求有效会话。

            守卫放在应用层而不是反向代理层：Caddy 的 basic_auth 只能给一个
            浏览器弹窗，既不能登出也没有身份；应用层才能做到「会话过期跳登录页」。
            """
            if auth.is_public(request.url.path):
                return await call_next(request)
            if auth.current_user(request) is None:
                return JSONResponse({"detail": "未登录或会话已过期"}, status_code=401)
            return await call_next(request)

    # 前端产物（web/dist）存在时同端口托管；开发时前端走 Vite 自己的端口
    dist = PROJECT_ROOT / "web" / "dist"
    if dist.exists():

        @app.middleware("http")
        async def static_cache_headers(request: Request, call_next):
            """静态资源分级缓存：带哈希的 assets 一年，index.html 每次回源校验。

            没有这层时 FastAPI 只发 ETag/Last-Modified、不发 Cache-Control，
            浏览器按启发式规则把 index.html 缓存住——结果是「部署成功了，
            但浏览器还在用旧 index.html，指着旧的哈希包」，页面看着没变化。
            """
            response = await call_next(request)
            path = request.url.path
            if path.startswith("/api"):
                return response
            if path.startswith("/assets/"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif response.headers.get("content-type", "").startswith("text/html"):
                response.headers["Cache-Control"] = "no-cache"
            return response

        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    return app


app = create_app()


def create_local_app() -> FastAPI:
    """只供监听回环地址的桌面启动命令使用。"""
    local_app = create_app(require_auth=False)

    @local_app.middleware("http")
    async def protect_local_api(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            allowed_origin = f"{request.url.scheme}://{request.url.netloc}"
            if request.headers.get("sec-fetch-site") == "cross-site" or (origin and origin != allowed_origin):
                return JSONResponse({"detail": "本机工作区仅接受同源请求"}, status_code=403)
        return await call_next(request)

    local_app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    return local_app
