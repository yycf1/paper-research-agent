"""单账号认证：首次初始化、密码哈希、服务端会话与接口守卫。

为什么是单账号而不是多租户：这个库的价值在「一个人越用越厚」，
7 张业务表与向量目录都是单用户假设，引入 user_id 会把 480 个测试和现有索引
全部拖进来重验，收益只有演示。真正的多用户见 docs/认证与产品化计划.md 第二节。

会话用服务端表 + 随机 token，而不是签名 cookie：
单机查一次 SQLite 的开销可忽略，换来「能强制下线、能看设备列表」。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.config import load_config

COOKIE_NAME = "pa_session"
SESSION_TTL_DAYS = 7
MIN_PASSWORD_LEN = 8
# 登录失败限流：单进程内存计数；当前部署是单 uvicorn 进程，够用
MAX_FAILURES = 5
FAILURE_WINDOW_SECONDS = 300
# 表键回收：过期时间戳在查询/清扫时删除，空键不留——公网下换 IP 洪水
# 也只能把表撑到 _SWEEP_AT 个键，而不是随攻击 IP 数无限增长
_SWEEP_AT = 128

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen  TEXT NOT NULL
);
"""

router = APIRouter()

_failures: dict[str, list[float]] = {}


# ---------------------------------------------------------------- 存储


def auth_db_path() -> Path:
    """认证库独立于 library.db：备份/重建文献库时不该把登录态一起清掉。"""
    return paths.data_dir(load_config()) / "auth.db"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- 密码


def hash_password(password: str) -> str:
    """scrypt 来自标准库，不引新依赖；参数固定写进字符串，便于以后升级。"""
    salt = os.urandom(16)
    n, r, p = 2**14, 8, 1
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(digest_hex) // 2,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


# ---------------------------------------------------------------- 用户


def needs_setup(db_path: Path | None = None) -> bool:
    conn = _connect(db_path or auth_db_path())
    try:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    finally:
        conn.close()


def create_user(username: str, password: str, db_path: Path | None = None) -> int:
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"密码至少 {MIN_PASSWORD_LEN} 位")
    conn = _connect(db_path or auth_db_path())
    try:
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
            (username, hash_password(password), _now().isoformat()),
        )
        conn.commit()
        return int(cur.lastrowid)
    except sqlite3.IntegrityError as exc:
        raise ValueError("用户名已存在") from exc
    finally:
        conn.close()


def verify_credentials(username: str, password: str, db_path: Path | None = None) -> int | None:
    conn = _connect(db_path or auth_db_path())
    try:
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE username = ?", (username,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or not verify_password(password, row["password_hash"]):
        return None
    return int(row["id"])


# ---------------------------------------------------------------- 会话


def create_session(user_id: int, db_path: Path | None = None) -> str:
    token = secrets.token_urlsafe(32)
    now = _now()
    conn = _connect(db_path or auth_db_path())
    try:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at, last_seen) VALUES (?,?,?,?,?)",
            (token, user_id, now.isoformat(),
             (now + timedelta(days=SESSION_TTL_DAYS)).isoformat(), now.isoformat()),
        )
        conn.commit()
    finally:
        conn.close()
    return token


def load_session(token: str | None, db_path: Path | None = None) -> dict | None:
    if not token:
        return None
    conn = _connect(db_path or auth_db_path())
    try:
        row = conn.execute(
            "SELECT s.token, s.expires_at, u.id, u.username "
            "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ?",
            (token,),
        ).fetchone()
        if row is None:
            return None
        if datetime.fromisoformat(row["expires_at"]) <= _now():
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
            return None
        # 活跃即续期：天天用的人不会被强制登出
        conn.execute("UPDATE sessions SET last_seen = ? WHERE token = ?", (_now().isoformat(), token))
        conn.commit()
        return {"id": int(row["id"]), "username": row["username"]}
    finally:
        conn.close()


def revoke_session(token: str | None, db_path: Path | None = None) -> None:
    if not token:
        return
    conn = _connect(db_path or auth_db_path())
    try:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
    finally:
        conn.close()


def revoke_all_sessions(user_id: int, db_path: Path | None = None) -> None:
    conn = _connect(db_path or auth_db_path())
    try:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- 限流


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _pruned(stamps: list[float], now: float) -> list[float]:
    cutoff = now - FAILURE_WINDOW_SECONDS
    return [s for s in stamps if s > cutoff]


def is_locked(request: Request) -> tuple[bool, int]:
    """返回 (是否锁定, 还需等待秒数)。过期时间戳随查询清理，空键直接回收。"""
    ip = _client_ip(request)
    stamps = _pruned(_failures.get(ip, []), time.time())
    if not stamps:
        _failures.pop(ip, None)  # 窗口外全部过期：删键而不是写回空列表
        return False, 0
    _failures[ip] = stamps
    if len(stamps) >= MAX_FAILURES:
        return True, max(1, int(FAILURE_WINDOW_SECONDS - (time.time() - stamps[0])))
    return False, 0


def record_failure(request: Request) -> None:
    now = time.time()
    if len(_failures) >= _SWEEP_AT:
        # 顺带全表清扫：窗口外的键全部回收，防止内存表被海量不同 IP 撑大
        for key in list(_failures):
            kept = _pruned(_failures[key], now)
            if kept:
                _failures[key] = kept
            else:
                del _failures[key]
    _failures.setdefault(_client_ip(request), []).append(now)


def clear_failures(request: Request) -> None:
    _failures.pop(_client_ip(request), None)


# ---------------------------------------------------------------- 接口


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordChange(BaseModel):
    """改密码必须带旧密码：单账号下「只校验登录态」等于任何拿到会话的人都能夺权。"""

    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=MIN_PASSWORD_LEN, max_length=256)


def _set_cookie(response: Response, token: str, request: Request) -> None:
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=SESSION_TTL_DAYS * 86400,
        httponly=True, samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def _workspace_id() -> str:
    """按当前 data_dir 生成稳定工作区标识，供前端隔离本机草稿与阅读状态。"""
    from paper_agent.server import deps
    from paper_agent.services.versions import digest

    return digest(str(paths.data_dir(deps.load_config()).resolve()))[:16]


@router.get("/me")
def api_me(request: Request, response: Response) -> dict:
    """前端启动时调用：同时告诉它「要不要初始化」和「当前是谁」。"""
    response.headers["X-Workspace-Id"] = _workspace_id()
    if not getattr(request.app.state, "auth_required", True):
        return {"auth_required": False, "user": None, "needs_setup": False}
    user = load_session(request.cookies.get(COOKIE_NAME))
    return {"user": user, "needs_setup": needs_setup()}


@router.post("/setup", status_code=201)
def api_setup(payload: Credentials, request: Request, response: Response) -> dict:
    response.headers["X-Workspace-Id"] = _workspace_id()
    if not needs_setup():
        raise HTTPException(status_code=409, detail="已完成初始化，请直接登录")
    username = payload.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    try:
        user_id = create_user(username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token = create_session(user_id)
    _set_cookie(response, token, request)
    clear_failures(request)
    return {"user": {"id": user_id, "username": username}}


@router.post("/login")
def api_login(payload: Credentials, request: Request, response: Response) -> dict:
    response.headers["X-Workspace-Id"] = _workspace_id()
    locked, wait = is_locked(request)
    if locked:
        raise HTTPException(status_code=429, detail=f"尝试过于频繁，请 {wait} 秒后再试")
    user_id = verify_credentials(payload.username.strip(), payload.password)
    if user_id is None:
        record_failure(request)
        raise HTTPException(status_code=401, detail="用户名或密码不正确")
    clear_failures(request)
    token = create_session(user_id)
    _set_cookie(response, token, request)
    return {"user": {"id": user_id, "username": payload.username.strip()}}


@router.post("/logout")
def api_logout(request: Request, response: Response) -> dict:
    revoke_session(request.cookies.get(COOKIE_NAME))
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.post("/password")
def api_change_password(payload: PasswordChange, request: Request) -> dict:
    """改密码并踢掉所有会话。

    错误用 400 而不是 401：401 会被前端统一解释成「会话过期」并跳登录页，
    用户输错一次旧密码就被踢出去，体验和语义都不对。
    """
    user = load_session(request.cookies.get(COOKIE_NAME))
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    if payload.current_password == payload.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与当前密码相同")
    conn = _connect(auth_db_path())
    try:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (user["id"],)
        ).fetchone()
        if row is None or not verify_password(payload.current_password, row["password_hash"]):
            raise HTTPException(status_code=400, detail="当前密码不正确")
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(payload.new_password), user["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    revoke_all_sessions(user["id"])
    return {"ok": True, "note": "密码已更新，所有设备需要重新登录"}


# ---------------------------------------------------------------- 守卫


PUBLIC_PREFIXES = ("/api/auth/login", "/api/auth/setup", "/api/auth/me", "/api/auth/logout")
PUBLIC_EXACT = ("/api/health",)


def is_public(path: str) -> bool:
    if path in PUBLIC_EXACT:
        return True
    if any(path.startswith(prefix) for prefix in PUBLIC_PREFIXES):
        return True
    # 静态资源与 SPA 外壳不含任何数据，放行才能渲染登录页
    return not path.startswith("/api")


def current_user(request: Request) -> dict | None:
    return load_session(request.cookies.get(COOKIE_NAME))
