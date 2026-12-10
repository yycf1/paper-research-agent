"""成本估算：分段口径、价格查找优先级、未配价格时的诚实体面。"""

from paper_agent.pricing import (
    CHARS_PER_TOKEN,
    cost_from_usage,
    estimate_analyze,
    estimate_index,
    estimate_paper,
    format_cost,
    price_for,
)


def test_chars_to_tokens():
    assert 0 == (0 // CHARS_PER_TOKEN)
    # 30 万字符约 8.5 万 tokens 的量级
    from paper_agent.pricing import chars_to_tokens
    assert chars_to_tokens(350_000) == 100_000


def test_short_paper_uses_one_window():
    """2 万字符 < 36000，只需要一段——两遍（实验提取 + 报告）各一次调用。"""
    est = estimate_analyze(20_000, {"llm": {"model": "deepseek-ai/DeepSeek-V3.2"}})
    assert est["windows"] == 1
    assert est["priced"] is True
    assert est["cost"] > 0


def test_long_paper_caps_at_four_windows():
    """30 万字符远超 4×36000，窗口数封顶 4——这是成本上界的来源。"""
    est = estimate_analyze(300_000, {"llm": {"model": "deepseek-ai/DeepSeek-V3.2"}})
    assert est["windows"] == 4


def test_estimate_grows_with_length_but_not_linearly():
    short = estimate_analyze(20_000, {"llm": {"model": "deepseek-ai/DeepSeek-V3.2"}})
    long = estimate_analyze(300_000, {"llm": {"model": "deepseek-ai/DeepSeek-V3.2"}})
    assert long["total_tokens"] > short["total_tokens"]
    # 15 倍字符量，token 只涨几倍：因为窗口封顶
    assert long["total_tokens"] < short["total_tokens"] * 15


def test_config_price_overrides_builtin():
    cfg = {"pricing": {"my-own-model": {"input": 100.0, "output": 200.0}}}
    assert price_for(cfg, "my-own-model") == {"input": 100.0, "output": 200.0}
    # 没配的走内置参考价
    assert price_for({}, "deepseek-ai/DeepSeek-V3.2")["input"] == 2.0


def test_unknown_model_reports_unpriced_instead_of_guessing():
    """查不到价格时必须说「未配置」，不能给一个看起来合理的假数字。"""
    est = estimate_analyze(50_000, {"llm": {"model": "no-such-model"}})
    assert est["priced"] is False
    assert est["cost"] is None
    assert est["total_tokens"] > 0  # 用量仍可估


def test_estimate_paper_total_needs_both_parts_priced():
    cfg = {
        "llm": {"model": "known-llm"},
        "embedding": {"model": "no-such-embed"},
        "pricing": {"known-llm": {"input": 2.0, "output": 8.0}},
    }
    out = estimate_paper(100_000, cfg)
    assert out["analyze"]["priced"] is True
    assert out["index"]["priced"] is False
    assert out["total_cost"] is None  # 只有一半能算，不给合计


def test_estimate_paper_total_when_all_priced():
    cfg = {
        "llm": {"model": "deepseek-ai/DeepSeek-V3.2"},
        "embedding": {"model": "BAAI/bge-m3"},
    }
    out = estimate_paper(120_000, cfg)
    assert out["total_cost"] is not None
    assert out["total_cost"] > 0
    # 合计 = 分析 + 索引（允许四舍五入误差）
    assert abs(out["total_cost"] - (out["analyze"]["cost"] + out["index"]["cost"])) < 0.01


def test_zero_text_has_no_windows():
    est = estimate_analyze(0, {"llm": {"model": "deepseek-ai/DeepSeek-V3.2"}})
    assert est["windows"] == 0
    assert est["prompt_tokens"] == 0


def test_embedding_has_overlap_uplift():
    """切块带重叠，索引 token 应略高于纯文本折算值。"""
    from paper_agent.pricing import chars_to_tokens
    est = estimate_index(35_000, {"embedding": {"model": "BAAI/bge-m3"}})
    assert est["tokens"] > chars_to_tokens(35_000)


def test_cost_from_usage():
    cfg = {"pricing": {"m": {"input": 1.0, "output": 2.0}}}
    # 100 万输入 + 50 万输出 = 1.0 + 1.0 = 2.0 元
    assert cost_from_usage("m", 1_000_000, 500_000, cfg) == 2.0
    assert cost_from_usage("unknown", 1000, 1000, cfg) is None


def test_format_cost():
    assert format_cost(None) == "未配置价格"
    assert format_cost(0) == "¥0"
    assert format_cost(0.0032) == "¥0.0032"
    assert format_cost(1.234) == "¥1.23"


# ---------------------------------------------------------------------------
# 截断 JSON 抢救（extraction/experiment_flow._repair_truncated_json）
# ---------------------------------------------------------------------------

import json as _json


def test_repair_truncated_json_keeps_complete_parts():
    """输出被 max_tokens 截断时，丢掉尾部不完整片段仍能解析出前面对的内容。"""
    from paper_agent.extraction.experiment_flow import _repair_truncated_json

    raw = '{"research_goal": "目标", "metrics": [{"name": "R"}, {"name": "P"}, {"name"'
    fixed = _repair_truncated_json(raw)
    assert fixed is not None
    data = _json.loads(fixed)
    assert data["research_goal"] == "目标"
    assert [m["name"] for m in data["metrics"]] == ["R", "P"]


def test_repair_truncated_json_passes_through_complete():
    from paper_agent.extraction.experiment_flow import _repair_truncated_json

    raw = '{"a": 1}'
    assert _json.loads(_repair_truncated_json(raw)) == {"a": 1}


def test_repair_truncated_json_returns_none_without_structure():
    from paper_agent.extraction.experiment_flow import _repair_truncated_json

    assert _repair_truncated_json("完全不是 JSON") is None
    assert _repair_truncated_json("") is None


def test_repair_truncated_json_handles_nested_and_unterminated_string():
    from paper_agent.extraction.experiment_flow import _repair_truncated_json

    raw = '{"method": {"key_components": ["A", "B", "C'
    data = _json.loads(_repair_truncated_json(raw))
    assert data["method"]["key_components"] == ["A", "B"]


def test_dedupe_strings_normalizes_case_and_punctuation():
    """多段合并时同一组件的大小写/标点变体不应重复保留。"""
    from paper_agent.extraction.experiment_flow import _dedupe_strings

    out = _dedupe_strings(["Gradient Clipping", "gradient-clipping", "Gradient  Clipping。", "Local DP"])
    assert out == ["Gradient Clipping", "Local DP"]
