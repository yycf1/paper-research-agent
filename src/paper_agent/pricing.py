"""LLM / Embedding 成本估算与记账。

两个用途：
1. **事前预估**——点「一键处理」之前告诉用户大概要花多少（analyze 要跑 LLM，
   index 要跑 embedding，都是真金白银）；
2. **事后记账**——CallLedger 里原本 cost 恒为 None，现在按价格表算出来。

价格表放在 config.yaml 的 `pricing` 段，用户可以自己改（官网上调价很常见）。
没配价格时返回 None，绝不瞎猜——宁可显示「未配置价格」，也不给一个错的数字。

估算口径（与 extraction 模块实际调用对齐）：
- 论文按 36000 字符分段，最多选 4 段（首、尾、含实验/结果标题的段）；
- 实验结构：每段一次 LLM 调用，输出上限 4096 tokens；
- 精读报告：每段一次（输出上限 1536），多段时再加一次综合（输出上限 2048）。
"""

from __future__ import annotations

# 内置参考价（人民币 / 百万 tokens），仅用于没在 config.yaml 配价格时兜底。
# 价格随厂商调整，实际以官网为准；用户可在 config.yaml 的 pricing 段覆盖。
DEFAULT_PRICING: dict[str, dict[str, float]] = {
    "deepseek-ai/DeepSeek-V3.2": {"input": 2.0, "output": 8.0},
    "deepseek-ai/DeepSeek-V3": {"input": 2.0, "output": 8.0},
    "Qwen/Qwen2.5-72B-Instruct": {"input": 4.13, "output": 4.13},
    "qwen3.8-max": {"input": 2.4, "output": 9.6},
    "qwen-max": {"input": 2.4, "output": 9.6},
    "qwen-plus": {"input": 0.8, "output": 2.0},
    "BAAI/bge-m3": {"input": 0.5, "output": 0.0},
    "BAAI/bge-reranker-v2-m3": {"input": 0.5, "output": 0.0},
}

# 与 extraction 模块保持一致的分段预算
SEGMENT_CHARS = 36_000
MAX_SEGMENTS = 4
# 中英混排的粗估：约 3.5 个字符 ≈ 1 token。英文论文实际约 4，中文约 1.5，
# 取中间值并对输出略偏保守（宁可高估一点，别让用户以为很便宜）。
CHARS_PER_TOKEN = 3.5


def price_for(cfg: dict | None, model: str) -> dict[str, float] | None:
    """查模型单价；优先用 config.yaml 的自定义价格，其次内置参考价。"""
    custom = ((cfg or {}).get("pricing") or {}).get(model)
    if isinstance(custom, dict) and ("input" in custom or "output" in custom):
        return {"input": float(custom.get("input", 0)), "output": float(custom.get("output", 0))}
    return DEFAULT_PRICING.get(model)


def chars_to_tokens(chars: int) -> int:
    return max(0, int(round(chars / CHARS_PER_TOKEN)))


def money(tokens: int, unit_price: float) -> float:
    """tokens × 元/百万 tokens。"""
    return tokens * unit_price / 1_000_000


def estimate_analyze(text_chars: int, cfg: dict | None, *, model: str | None = None) -> dict:
    """估算一篇论文「提取实验结构 + 生成精读报告」的 token 与费用。

    windows 的选取与 document_windows 一致：段数 = min(ceil(chars/36000), 4)。
    每段实际字符数取 min(36000, 剩余)，不做精确切分——差异在百分位级别，
    对「这是三毛还是三块」的判断没有影响。
    """
    llm_cfg = (cfg or {}).get("llm") or {}
    model = model or llm_cfg.get("model") or ""
    text_chars = max(0, int(text_chars))
    if text_chars == 0:
        windows = 0
    else:
        windows = min(-(-text_chars // SEGMENT_CHARS), MAX_SEGMENTS)  # ceil

    # 输入：每段都要分别喂给实验提取和报告生成，两遍
    seg_chars_total = min(text_chars, windows * SEGMENT_CHARS)
    prompt_chars = seg_chars_total * 2
    if windows > 1:
        # 多段报告还要一次综合：喂进去的是各段笔记（每段最多 6000 字符）+ 模板
        prompt_chars += windows * 6000 + 2000

    # 输出：实验 JSON 结构化输出通常 1000~1500 tokens；报告 600~1000 中文字 ≈ 900 tokens。
    # 取上限的 60% 作为期望值（模型很少真的吃满 max_tokens）。
    completion_tokens = int(windows * 4096 * 0.6) + int(windows * 1536 * 0.6) + (2048 if windows > 1 else 0)

    prompt_tokens = chars_to_tokens(prompt_chars)
    price = price_for(cfg, model)
    cost = None if price is None else money(prompt_tokens, price["input"]) + money(completion_tokens, price["output"])
    return {
        "model": model,
        "windows": windows,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cost": None if cost is None else round(cost, 4),
        "priced": price is not None,
    }


def estimate_index(text_chars: int, cfg: dict | None, *, model: str | None = None) -> dict:
    """估算向量索引的 embedding 费用。

    切块会带重叠，实际 token 略高于纯文本，按 1.15 倍系数上浮。
    """
    emb_cfg = (cfg or {}).get("embedding") or {}
    model = model or emb_cfg.get("model") or ""
    tokens = int(chars_to_tokens(max(0, int(text_chars))) * 1.15)
    price = price_for(cfg, model)
    cost = None if price is None else money(tokens, price["input"])
    return {
        "model": model,
        "tokens": tokens,
        "cost": None if cost is None else round(cost, 4),
        "priced": price is not None,
    }


def estimate_paper(text_chars: int, cfg: dict | None) -> dict:
    """一篇论文从「有全文」到「可问答」的增量费用（分析 + 索引）。"""
    analyze = estimate_analyze(text_chars, cfg)
    index = estimate_index(text_chars, cfg)
    costs = [x["cost"] for x in (analyze, index) if x["cost"] is not None]
    return {
        "text_chars": text_chars,
        "analyze": analyze,
        "index": index,
        "total_cost": round(sum(costs), 4) if len(costs) == 2 else None,
        "note": "估算依据：config.yaml 的 pricing 价格表与分段预算；实际用量以接口返回为准。",
    }


def cost_from_usage(model: str, prompt: int, completion: int, cfg: dict | None) -> float | None:
    """事后记账：按实际用量算钱。未配价格时返回 None。"""
    price = price_for(cfg, model)
    if price is None:
        return None
    return round(money(int(prompt or 0), price["input"]) + money(int(completion or 0), price["output"]), 6)


def format_cost(value: float | None) -> str:
    """给人看的金额：小额给到分位以下，避免一律显示 ¥0.00。"""
    if value is None:
        return "未配置价格"
    if value == 0:
        return "¥0"
    if value < 0.01:
        return f"¥{value:.4f}"
    return f"¥{value:.2f}"
