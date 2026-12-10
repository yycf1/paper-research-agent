"""M0 冒烟测试：配置可加载、LangGraph 图可执行。"""

from paper_agent.config import load_config
from paper_agent.graph.selfcheck import run_graph_selfcheck


def test_config_loads():
    cfg = load_config()
    assert "llm" in cfg and "embedding" in cfg
    assert cfg["llm"]["base_url"].startswith("http")


def test_selfcheck_graph_runs():
    result = run_graph_selfcheck()
    assert "langgraph" in result["message"]
    assert result["steps"] == ["prepare", "finish"]
