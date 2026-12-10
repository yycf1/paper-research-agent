"""测试默认全离线：不发外部请求，不消耗模型额度。

三层防护：
  1. HTTP 客户端层（主）：httpx 与 httpx2 的 Client.send 默认抛错。
     注意 openai 3.x 用的是 **httpx2**（独立包），只拦 httpx 等于没拦；
     而开发机常配 HTTP_PROXY=127.0.0.1:xxxx，走代理时 socket 目标是回环地址，
     只拦 socket 也会静默放行。MockTransport 放行。
  2. socket 层（辅）：禁止连接非本机地址，挡住不经 HTTP 客户端的直连。
  3. 生成侧 key 抹空：保留「未配置密钥」这条分支的可测性。

真实模型只用于标注 `@pytest.mark.live` 的测试，且必须显式开启：
    pytest --live-models -m live
"""
import importlib
import socket
from dataclasses import replace

import pytest

_ALLOWED_HOSTS = {"127.0.0.1", "::1", "localhost"}
_HTTP_CLIENT_MODULES = ("httpx", "httpx2")


def pytest_addoption(parser):
    parser.addoption(
        "--live-models",
        action="store_true",
        default=False,
        help="允许标注 live 的测试访问外网并调用真实模型（会消耗额度）",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "live: 需要真实模型额度，默认跳过")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live-models"):
        return
    skip = pytest.mark.skip(reason="需要真实模型额度：加 --live-models 显式开启")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


def _blocked_message(request) -> str:
    return (
        f"测试默认禁止出网请求（{request.method} {request.url}）。"
        "需要真实调用时加 --live-models 并标注 @pytest.mark.live。"
    )


def _guard_http_clients(monkeypatch) -> None:
    """只拦「真网络传输」：HTTPTransport 会出网，ASGI/Mock/自定义传输是进程内的。

    starlette 的 TestClient 继承自 httpx2.Client，用 ASGITransport 发到 http://testserver，
    那是进程内调用、不出网——按「非 MockTransport 就拦」会把整个 API 测试打死。
    """
    modules = []
    network_transports = []
    for module_name in _HTTP_CLIENT_MODULES:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        modules.append(module)
        transport = getattr(module, "HTTPTransport", None)
        if transport is not None:
            network_transports.append(transport)
    network = tuple(network_transports)

    def is_network(transport) -> bool:
        return bool(network) and isinstance(transport, network)

    for module in modules:
        client_cls = getattr(module, "Client", None)
        if client_cls is not None:
            original = client_cls.send

            def guarded(self, request, *args, _orig=original, **kwargs):
                if is_network(getattr(self, "_transport", None)):
                    raise RuntimeError(_blocked_message(request))
                return _orig(self, request, *args, **kwargs)

            monkeypatch.setattr(client_cls, "send", guarded, raising=False)

        async_cls = getattr(module, "AsyncClient", None)
        if async_cls is not None:
            original_async = async_cls.send

            async def guarded_async(self, request, *args, _orig=original_async, **kwargs):
                if is_network(getattr(self, "_transport", None)):
                    raise RuntimeError(_blocked_message(request))
                return await _orig(self, request, *args, **kwargs)

            monkeypatch.setattr(async_cls, "send", guarded_async, raising=False)


@pytest.fixture(autouse=True)
def offline_llm_endpoint(monkeypatch, request):
    live = request.config.getoption("--live-models") and "live" in request.node.keywords
    if live:
        return

    # 默认关闭登录守卫：业务测试关心的是接口行为，不是认证。
    # 认证本身由 tests/test_auth.py 用显式开启的 app 覆盖。
    from paper_agent.server import app as app_module

    monkeypatch.setattr(app_module, "_REQUIRE_AUTH", False)

    _guard_http_clients(monkeypatch)

    real_connect = socket.socket.connect

    def guarded_connect(self, address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, str) and host in _ALLOWED_HOSTS:
            return real_connect(self, address, *args, **kwargs)
        raise RuntimeError(
            f"测试默认禁止外网连接（目标 {address!r}）。"
            "需要真实调用时加 --live-models 并标注 @pytest.mark.live。"
        )

    monkeypatch.setattr(socket.socket, "connect", guarded_connect, raising=False)

    from paper_agent import llm

    resolve = llm.resolve_endpoint
    monkeypatch.setattr(llm, "resolve_endpoint", lambda raw: replace(resolve(raw), api_key=""))
