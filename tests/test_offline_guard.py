"""离线守卫的回归测试：谁把出网拦截删了，这里就会红。

这些用例本身不花钱——它们验证的是「测试环境发不出真实请求」。
"""
import socket

import httpx
import pytest


def test_http_egress_is_blocked():
    with pytest.raises(RuntimeError, match="禁止出网请求"):
        httpx.get("https://example.com", timeout=5)


def test_direct_socket_egress_is_blocked():
    # TEST-NET-3 保留地址，即使守卫失效也不会真的连上外部服务
    with pytest.raises(RuntimeError, match="禁止外网连接"):
        socket.create_connection(("203.0.113.1", 443), timeout=2)


def test_embedder_cannot_succeed_offline():
    from paper_agent.rag.embedder import embed

    try:
        vectors = embed(["offline guard"])
    except Exception:
        return
    pytest.fail(f"离线环境下 embed 不应成功，实际返回 {len(vectors)} 条向量")


def test_reranker_cannot_reach_provider():
    from paper_agent.rag.reranker import rerank
    from paper_agent.rag.vectorstore import Hit

    hit = Hit(paper_id="x", title="t", section="s", page=1, text="body", distance=0.1)
    with pytest.raises(Exception):
        rerank("q", [hit], {"base_url": "https://api.example.com/v1", "api_key_env": "LLM_API_KEY"}, k=1)


@pytest.mark.live
def test_live_tests_are_skipped_by_default():
    pytest.fail("未加 --live-models 时不应执行 live 测试")
