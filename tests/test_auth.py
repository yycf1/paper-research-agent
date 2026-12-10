"""认证回归：未登录拦得住、登录成功、会话失效、限流与改密踢线。

这些用例显式开启守卫（其余测试默认关闭），确保「关掉守卫」不会掩盖鉴权失效。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from paper_agent.server import auth


@pytest.fixture
def secure_client(tmp_path, monkeypatch):
    db = tmp_path / "auth.db"
    monkeypatch.setattr(auth, "auth_db_path", lambda: db)
    auth._failures.clear()
    from paper_agent.server.app import create_app

    with TestClient(create_app(require_auth=True)) as client:
        yield client
    auth._failures.clear()


def _setup(client, username="owner", password="correct-horse"):
    return client.post("/api/auth/setup", json={"username": username, "password": password})


def test_unauthenticated_api_is_rejected(secure_client):
    resp = secure_client.get("/api/papers")
    assert resp.status_code == 401
    assert "detail" in resp.json()
    # 响应体不能夹带任何业务数据
    assert "papers" not in resp.text


def test_health_and_auth_endpoints_stay_public(secure_client):
    assert secure_client.get("/api/health").status_code == 200
    me = secure_client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["needs_setup"] is True
    assert me.json()["user"] is None


def test_local_app_enters_without_login_and_requires_local_origin():
    from paper_agent.server.app import create_local_app

    with TestClient(create_local_app(), base_url="http://127.0.0.1:8000") as client:
        assert client.get("/api/auth/me").json() == {
            "auth_required": False, "user": None, "needs_setup": False,
        }
        assert client.get("/api/papers?limit=0").status_code == 422
        assert client.get("/api/auth/me", headers={"Host": "example.test"}).status_code == 400
        assert client.get("/api/auth/me", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.get("/api/auth/me", headers={"Origin": "http://example.test"}).status_code == 403
        assert client.get("/api/auth/me", headers={"Origin": "http://127.0.0.1:8000"}).status_code == 200


def test_setup_then_access(secure_client):
    created = _setup(secure_client)
    assert created.status_code == 201
    assert created.json()["user"]["username"] == "owner"
    # 建号即登录：cookie 生效后业务接口可用
    assert secure_client.get("/api/auth/me").json()["user"]["username"] == "owner"
    assert secure_client.get("/api/papers").status_code == 200


def test_setup_is_single_shot(secure_client):
    _setup(secure_client)
    again = _setup(secure_client, username="intruder", password="another-pass")
    assert again.status_code == 409


def test_setup_rejects_short_password(secure_client):
    resp = _setup(secure_client, password="short")
    assert resp.status_code == 400


def test_logout_invalidates_server_side_session(secure_client):
    _setup(secure_client)
    token = secure_client.cookies.get(auth.COOKIE_NAME)
    assert secure_client.post("/api/auth/logout").status_code == 200
    # 即使把旧 cookie 硬塞回去，服务端已删会话，仍应 401
    secure_client.cookies.set(auth.COOKIE_NAME, token)
    assert secure_client.get("/api/papers").status_code == 401


def test_wrong_password_is_rejected(secure_client):
    _setup(secure_client)
    secure_client.cookies.clear()
    bad = secure_client.post("/api/auth/login", json={"username": "owner", "password": "wrong"})
    assert bad.status_code == 401
    assert "不正确" in bad.json()["detail"]


def test_login_succeeds_after_logout(secure_client):
    _setup(secure_client)
    secure_client.post("/api/auth/logout")
    ok = secure_client.post("/api/auth/login", json={"username": "owner", "password": "correct-horse"})
    assert ok.status_code == 200
    assert secure_client.get("/api/papers").status_code == 200


def test_forged_token_is_rejected(secure_client):
    _setup(secure_client)
    secure_client.cookies.set(auth.COOKIE_NAME, "not-a-real-token")
    assert secure_client.get("/api/papers").status_code == 401


def test_repeated_failures_lock_the_client(secure_client):
    _setup(secure_client)
    secure_client.post("/api/auth/logout")
    for _ in range(auth.MAX_FAILURES):
        assert secure_client.post(
            "/api/auth/login", json={"username": "owner", "password": "wrong"}
        ).status_code == 401
    locked = secure_client.post(
        "/api/auth/login", json={"username": "owner", "password": "correct-horse"}
    )
    assert locked.status_code == 429


def test_password_change_kicks_all_sessions(secure_client):
    _setup(secure_client)
    first = secure_client.cookies.get(auth.COOKIE_NAME)
    changed = secure_client.post("/api/auth/password", json={
        "current_password": "correct-horse", "new_password": "new-password-9",
    })
    assert changed.status_code == 200
    secure_client.cookies.set(auth.COOKIE_NAME, first)
    assert secure_client.get("/api/papers").status_code == 401


def test_password_change_requires_current_password(secure_client):
    """旧密码错误必须是 400：401 会被前端当成会话过期，把用户踢回登录页。"""
    _setup(secure_client)
    bad = secure_client.post("/api/auth/password", json={
        "current_password": "wrong-password", "new_password": "new-password-9",
    })
    assert bad.status_code == 400
    assert "当前密码" in bad.json()["detail"]
    # 输错旧密码不应该丢掉现有会话
    assert secure_client.get("/api/papers").status_code == 200


def test_password_change_rejects_reuse(secure_client):
    _setup(secure_client)
    same = secure_client.post("/api/auth/password", json={
        "current_password": "correct-horse", "new_password": "correct-horse",
    })
    assert same.status_code == 400
    assert "相同" in same.json()["detail"]


def test_password_change_rejects_short_new_password(secure_client):
    _setup(secure_client)
    short = secure_client.post("/api/auth/password", json={
        "current_password": "correct-horse", "new_password": "short",
    })
    assert short.status_code == 422


def test_new_password_actually_works(secure_client):
    _setup(secure_client)
    secure_client.post("/api/auth/password", json={
        "current_password": "correct-horse", "new_password": "brand-new-pass",
    })
    secure_client.cookies.clear()
    assert secure_client.post("/api/auth/login", json={
        "username": "owner", "password": "correct-horse",
    }).status_code == 401
    assert secure_client.post("/api/auth/login", json={
        "username": "owner", "password": "brand-new-pass",
    }).status_code == 200


def test_expired_session_is_rejected(secure_client, tmp_path, monkeypatch):
    _setup(secure_client)
    token = secure_client.cookies.get(auth.COOKIE_NAME)
    # 直接把会话改成已过期，验证过期分支而不是删会话分支
    import sqlite3

    conn = sqlite3.connect(tmp_path / "auth.db")
    conn.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE token = ?", (token,))
    conn.commit()
    conn.close()
    secure_client.cookies.set(auth.COOKIE_NAME, token)
    assert secure_client.get("/api/papers").status_code == 401


# ---------------------------------------------------------------------------
# 限流表回收：过期空键不残留，大表顺带清扫（防公网 IP 洪水撑大内存）
# ---------------------------------------------------------------------------


def _fake_request(ip: str):
    from types import SimpleNamespace

    return SimpleNamespace(headers={}, client=SimpleNamespace(host=ip))


def test_expired_keys_are_recycled_on_check():
    import time

    auth._failures.clear()
    try:
        auth._failures["1.2.3.4"] = [time.time() - auth.FAILURE_WINDOW_SECONDS - 5]
        locked, wait = auth.is_locked(_fake_request("1.2.3.4"))
        assert (locked, wait) == (False, 0)
        assert "1.2.3.4" not in auth._failures  # 空键删除，不写回空列表

        # 窗口内的失败仍然有效：锁定语义不变
        auth._failures["5.6.7.8"] = [time.time()] * auth.MAX_FAILURES
        locked, _ = auth.is_locked(_fake_request("5.6.7.8"))
        assert locked is True
        assert "5.6.7.8" in auth._failures
    finally:
        auth._failures.clear()


def test_large_table_sweeps_expired_keys():
    import time

    auth._failures.clear()
    try:
        expired = time.time() - auth.FAILURE_WINDOW_SECONDS - 5
        for i in range(auth._SWEEP_AT):
            auth._failures[f"10.0.{i}.1"] = [expired]
        auth.record_failure(_fake_request("10.9.9.9"))  # 触发全表清扫
        assert set(auth._failures) == {"10.9.9.9"}  # 过期键全部回收，只剩新键
        assert len(auth._failures["10.9.9.9"]) == 1
    finally:
        auth._failures.clear()
