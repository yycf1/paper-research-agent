"""实验知识提取：解析后的论文文本 → experiment.json。

设计要点（对应 PLAN.md §6）：
- 逐字段 confidence + unverified_claims 防编造；
- 代码/数据集链接用正则从原文确定性提取，与 LLM 结果取并集；
- 本模块是二期复现功能的唯一输入契约，字段宁多勿缺。
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from paper_agent.extraction.coverage import add_usage, document_windows
from paper_agent.llm import chat, parse_json_reply

MAX_INPUT_CHARS = 36_000  # 超长论文截断（DeepSeek-V3 上下文足够，主要控成本）

_CODE_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|gitee\.com)/[\w.\-/]+",
    re.IGNORECASE,
)
_DATA_URL_RE = re.compile(
    r"https?://[\w.\-/]*?(?:huggingface\.co/datasets|zenodo\.org|figshare\.com|"
    r"kaggle\.com/datasets|paperswithcode\.com/dataset)[\w.\-/]*",
    re.IGNORECASE,
)
_FLOAT_RE = re.compile(r"-?\d+(?:\.\d+)?")

_FIELDS = [
    "research_goal", "method", "datasets", "hyperparameters", "experiment_steps",
    "metrics", "main_results", "conclusions", "repro_assets", "reproducibility_notes",
]

_PROMPT = """你是论文实验流程结构化助手。只依据我提供的论文文本提取信息，禁止编造。

任务：输出一个 JSON 对象（不要输出任何其它内容），字段如下：
{{
  "research_goal": "一句话研究目标",
  "method": {{"name": "方法名称", "architecture": "模型/架构描述", "key_components": ["关键组件"]}},
  "datasets": [{{"name": "数据集名", "source": "来源/获取方式", "split": "划分方式（未说明则留空）"}}],
  "hyperparameters": {{"参数名": "取值（文中未说明的不要写）"}},
  "experiment_steps": [{{"step": 1, "description": "步骤概述", "details": "关键细节"}}],
  "metrics": [{{"name": "完整指标名（保留 @K 等参数）", "value": "论文报告值", "baseline": "对比基线及取值（未说明则留空）", "model": "该数值所属模型", "task": "实验任务", "dataset": "该数值对应数据集", "split": "训练/验证/测试划分", "definition": "指标定义与参数", "unit": "数值单位/比例或百分比", "evaluation_protocol": "评估协议与设置"}}],
  "main_results": "主要结果描述",
  "conclusions": "主要结论",
  "repro_assets": {{"code_url": ["官方或第三方代码仓库"], "dataset_urls": ["数据集下载地址"], "project_page": ["项目主页"]}},
  "reproducibility_notes": "可复现性评估：代码/数据是否公开、作者是否给出足够细节、缺失哪些信息",
  "confidence": {{"字段名": "high|medium|low"}}   // 对每个非空字段给置信度；依据不足写 low
}}

要求：
1. 文中未明确说明的信息一律不填，并在 "unverified_claims" 数组里列出你为补全结构所做的推断（没有推断则给空数组）；
2. 链接必须来自原文，不要自己构造；
3. confidence 里未提及的字段可不写。
4. 每项指标的实验条件必须有原文依据；不得把不同表格、数据集或模型的条件拼到一起。没有对应关系就留空。
5. **术语一律保留原文语言，不要翻译**。key_components 尤其重要：多段抽取后要合并，
   翻译成中文会导致同一组件被当成两个（"Local Differential Privacy (LDP)" 与
   "本地差分隐私（LDP）"），去重失效。key_components 最多 8 条，按重要性排序，
   不要把一句话里的并列名词逐个拆成独立条目。
6. **metrics[].value 必须是绝对值**（如 0.912、12.7%、36.4 dB），不要写
   "up to 5.26% improvement" 这类相对说法；原文只给相对提升时，把绝对值留空、
   把相对说法写进 baseline（例如 "较 FeSoG 提升 5.26%"），并在 confidence.metrics 标 low。
7. metrics 优先从结果表格抄：同一指标在不同数据集/模型上的数值分开列，不要合并成一条；
   **最多 20 条**，优先主实验表（对比基线的那张），次要消融可省略。

论文文本（可能被截断）：
---
{paper_text}
---"""


def _strip_trailing_punct(urls: list[str]) -> list[str]:
    """URL 尾部标点是句子成分，不是链接的一部分。"""
    return [u.rstrip(".,;:)」】") for u in urls]


def extract_repro_urls(text: str) -> dict[str, list[str]]:
    """正则确定性提取复现资产链接（LLM 结果的兜底与校验）。"""
    def seen(urls):
        return list(dict.fromkeys(_strip_trailing_punct(urls)))
    return {
        "code_url": seen(_CODE_URL_RE.findall(text)),
        "dataset_urls": seen(_DATA_URL_RE.findall(text)),
    }


def merge_repro_assets(llm_assets: dict, regex_assets: dict[str, list[str]]) -> dict:
    """LLM 与正则结果取并集（去重、保序，LLM 的在前）。"""
    merged: dict[str, list[str]] = {}
    for key in ("code_url", "dataset_urls", "project_page"):
        llm_urls = [u for u in (llm_assets.get(key) or []) if isinstance(u, str) and u]
        merged[key] = list(dict.fromkeys(llm_urls + regex_assets.get(key, [])))
    return merged


def normalize_experiment(data: dict, *, paper_text: str, usage: dict) -> dict:
    """校验并补全 LLM 输出：必填字段缺失给空值；复现资产并入正则结果。"""
    if not isinstance(data, dict):
        raise ValueError("LLM 输出不是 JSON 对象")
    out = {
        key: (value if value is not None else _EMPTY_DEFAULTS[key])
        for key, value in ((k, data.get(k)) for k in _FIELDS)
    }
    out["confidence"] = data.get("confidence") or {}
    out["unverified_claims"] = [
        c for c in (data.get("unverified_claims") or []) if isinstance(c, str) and c
    ]
    llm_assets = out["repro_assets"] if isinstance(out["repro_assets"], dict) else {}
    out["repro_assets"] = merge_repro_assets(llm_assets, extract_repro_urls(paper_text))
    out["token_usage"] = usage
    out["generated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    return out


_EMPTY_DEFAULTS: dict[str, object] = {
    "research_goal": "",
    "method": {"name": "", "architecture": "", "key_components": []},
    "datasets": [],
    "hyperparameters": {},
    "experiment_steps": [],
    "metrics": [],
    "main_results": "",
    "conclusions": "",
    "repro_assets": {"code_url": [], "dataset_urls": [], "project_page": []},
    "reproducibility_notes": "",
}


def _repair_truncated_json(text: str) -> str | None:
    """把被 max_tokens 截断的 JSON 修成可解析：切掉尾部不完整片段并闭合括号。

    实测教训：一篇 32 条指标的表会撑爆输出上限，JSON 在字符串中间被切断，
    整篇论文的分析因此作废（重问一次仍然炸）。丢掉最后几条数据远好过全丢。
    只在正常解析失败时兜底——修出来的结果会被标记为 low 置信度并记入未验证声明。
    """
    start = text.find("{")
    if start < 0:
        return None
    s = text[start:]
    stack: list[str] = []
    in_str = esc = False
    cut: int | None = None  # 最后一个逗号位置：从这里切开不会留下半个元素
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            if not stack:
                return s[:i + 1]  # 本来就完整
        elif ch == ",":
            cut = i
    if cut is None:
        return None
    body = s[:cut]
    # 重新统计 body 的未闭合括号（body 已被截短，原 stack 不再适用）
    stack2: list[str] = []
    in_str = esc = False
    for ch in body:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack2.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack2:
                stack2.pop()
    if in_str:
        body += '"'
    return body + "".join(reversed(stack2))


_REASK_INSTRUCTION = (
    "上面的回复无法解析为 JSON。请严格重新回答：只输出一个 JSON 对象，"
    "不要任何解释、Markdown 围栏或其它文字。"
)


def _extract_segment(markdown: str, *, chat_fn=chat) -> dict:
    """从解析文本提取 experiment.json；解析失败/空回复时带上下文重问一次。

    chat_fn 可注入便于离线测试。
    """
    paper_text = markdown
    prompt = "输入可能只是论文的一个分段。未提及仅指当前输入，不能断言全文缺失。\n" + _PROMPT.format(paper_text=paper_text)
    reply, usage = chat_fn(
        [{"role": "user", "content": prompt}],
        max_tokens=8192,
        temperature=0.1,
    )
    try:
        data = parse_json_reply(reply)
    except ValueError as exc:
        # 先试着抢救截断的 JSON：丢掉尾部不完整片段通常还能拿到大部分字段
        salvaged = _repair_truncated_json(reply or "")
        if salvaged:
            try:
                data = parse_json_reply(salvaged)
                data.setdefault("unverified_claims", []).append(
                    "输出被长度上限截断，尾部内容未提取；指标等列表可能不全，请核对原文表格")
                data.setdefault("confidence", {})["metrics"] = "low"
                return normalize_experiment(data, paper_text=paper_text, usage=usage)
            except ValueError:
                pass
        reply2, usage2 = chat_fn(
            [
                {"role": "user", "content": prompt},
                {"role": "assistant", "content": (reply or "(空回复)")[:2000]},
                {"role": "user", "content": _REASK_INSTRUCTION},
            ],
            max_tokens=8192,
            temperature=0.0,
        )
        usage = {
            "prompt": usage["prompt"] + usage2["prompt"],
            "completion": usage["completion"] + usage2["completion"],
            "model": usage2["model"],
        }
        try:
            data = parse_json_reply(reply2)
        except ValueError:
            raise ValueError(f"重问后仍无法解析 JSON（首次错误：{exc}）") from exc
    return normalize_experiment(data, paper_text=paper_text, usage=usage)


def _dedupe_strings(items: list) -> list:
    """字符串列表按归一化形式去重，非字符串原样保留。

    多段抽取时同一组件常以大小写/标点差异重复出现（"Gradient Clipping" 与
    "gradient-clipping"）。合并原来只按 JSON 完全相等去重，抓不到这类近重复。
    注意：翻译导致的重复（中英各一条）靠 prompt 约束术语语言，不在这里猜。
    """
    seen: set[str] = set()
    out: list = []
    for item in items:
        if not isinstance(item, str):
            out.append(item)
            continue
        key = re.sub(r"[\s\-_.,;:()（）\[\]{}·、，。；：]+", "", item.lower())
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _meaningful(value):
    if isinstance(value, dict):
        return any(_meaningful(v) for v in value.values())
    if isinstance(value, list):
        return any(_meaningful(v) for v in value)
    return value is not None and value != ""


def extract_experiment(markdown: str, *, chat_fn=chat) -> dict:
    windows, coverage = document_windows(markdown, segment_chars=MAX_INPUT_CHARS)
    if not windows:
        raise ValueError("解析文本为空，不能提取实验结构")
    results = [_extract_segment(w["text"], chat_fn=chat_fn) for w in windows]
    merged = dict(results[0])
    usage = {}
    conflicts = []
    for result in results:
        usage = add_usage(usage, result.get("token_usage", {}))
    for field in _FIELDS:
        values = [r[field] for r in results if _meaningful(r.get(field))]
        unique = list({json.dumps(v, ensure_ascii=False, sort_keys=True): v for v in values}.values())
        if not unique:
            continue
        if all(isinstance(v, list) for v in unique):
            merged[field] = _dedupe_strings(list({
                json.dumps(item, ensure_ascii=False, sort_keys=True): item
                for value in unique for item in value}.values()))
        elif len(unique) == 1:
            merged[field] = unique[0]
        elif all(isinstance(v, dict) for v in unique):
            combined = {}
            for value in unique:
                for key, item in value.items():
                    if not _meaningful(item):
                        continue
                    if key not in combined:
                        combined[key] = item
                    elif isinstance(item, list) and isinstance(combined[key], list):
                        combined[key] = list({json.dumps(v, ensure_ascii=False, sort_keys=True): v
                                              for v in combined[key] + item}.values())
                    elif combined[key] != item:
                        conflicts.append(f"分段 {field}.{key} 存在冲突，主字段暂保留首个候选，需核对原文")
                        merged.setdefault("confidence", {})[field] = "low"
            merged[field] = combined
        elif field in {"main_results", "conclusions", "reproducibility_notes"} and all(isinstance(v, str) for v in unique):
            merged[field] = "\n".join(f"分段候选 {i}：{v}" for i, v in enumerate(unique, 1))
            merged.setdefault("confidence", {})[field] = "low"
        else:
            conflicts.append(f"分段 {field} 存在多个候选或冲突，需结合原文核对；主字段暂保留首个候选")
            merged[field] = unique[0]
            merged.setdefault("confidence", {})[field] = "low"
    assets = {key: list(dict.fromkeys(url for result in results for url in result["repro_assets"].get(key, [])))
              for key in ("code_url", "dataset_urls", "project_page")}
    merged["repro_assets"] = merge_repro_assets(assets, extract_repro_urls(markdown))
    merged["unverified_claims"] = list(dict.fromkeys(
        [c for r in results for c in r.get("unverified_claims", [])] + conflicts))
    merged["token_usage"] = usage
    merged["coverage"] = coverage
    if len(results) > 1:
        merged["segment_candidates"] = [{"range": coverage["ranges"][i], "fields": {k: r[k] for k in _FIELDS}}
                                         for i, r in enumerate(results)]
    return merged
