"""Function-calling 主循环：模型看到工具注册表 → 自主发起 tool_calls →
执行器跑真实工具 → 结果以 role=tool 消息回填 → 模型继续决策，直到给出
最终回答或触发护栏。

与 M5 意图路由（classify_intent 单次分类 → Python 硬编码分发）的本质区别：
- 路由模式：控制流在代码里，LLM 只产出参数，一次调用一条固定路径；
- 循环模式：控制流在模型手里，它看得到每步工具结果，可以改关键词重搜、
  先检索再入库、检索完顺带就库内内容追问——多步任务的编排由模型自主完成。

护栏四件套（M15，prompt 约束只是建议，这里全是代码强制）：
- max_steps 步数熔断：防止模型无限循环烧 token；触达后强制无工具总结（软着陆）；
- token_budget 预算：步数限制不了单步成本（每步重放全部历史），预算按实际
  用量在下一轮调用前拦截，与 max_steps 并列双闸；
- 循环检测：同 (工具名, 参数) 签名第 2 次执行时回填警告、第 3 次直接拒绝
  执行——重复调用不会产生新结果，早拦早省；
- 错误回填：工具失败不抛给用户，而是作为 status 消息回给模型自行纠正；
  其中 retryable_error（限流）由框架按 retry_after 自动重试一次。
上下文保护（M28 滑动窗口）：function-calling 协议要求 tool_calls 与 tool
结果一一配对、不能从中间删消息，压缩只能改写老 tool 消息的内容——最近
keep_steps 步的结果原样保留，滑出窗口的压成一句话摘要桩；单条 tool 消息
另有 4000 字符截断（llm.tool_message），compare_papers 的结果按剩余上下文
自适应放宽（_compare_message_budget），候选列表封顶在 executor 侧。
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from paper_agent import llm
from paper_agent.agent.executor import ToolExecutor
from paper_agent.llm import ChatResponse, assistant_message, tool_message
from paper_agent.tools import ToolResult
from paper_agent.observability import (CallLedger, current_ledger, task_observation,
                                       observed_call, call_stage, current_summary)
from paper_agent.agent.verification import library_snapshot, validate_contract, verify_outcome

DEFAULT_MAX_STEPS = 8
DEFAULT_TOKEN_BUDGET = 120_000
DEFAULT_KEEP_STEPS = 4  # 最近 N 步工具结果原样保留；0 = 关闭压缩（全量回填的旧行为）
MAX_AUTO_RETRY_WAIT = 30  # 自动重试等待上限（秒），防止 retry_after 异常大阻塞 CLI

# compare_papers 结果是单条 tool 消息里最大的块（最多 6 篇 × 5 块证据 + 字段候选）。
# 固定 100k 上限在两种情况下会当场撑爆上下文：小窗口模型（如 32k），或长任务
# 后期对话本身已接近窗口——滑动窗口只压缩「更早」的步骤，救不了正在写入的这条。
# 因此预算随剩余上下文自适应：窗口 − 最近一次决策调用已用量 − 预留。
COMPARE_MSG_MAX_CHARS = 100_000
COMPARE_MSG_MIN_CHARS = 8_000  # 自适应下限：再小不如直接走普通截断
CONTEXT_RESERVE_TOKENS = 12_000  # 给后续轮次与最终总结留的余量
CHARS_PER_TOKEN = 1.6  # 粗略换算：中文≈1 token/字，英文≈4 字符/token，取中间偏保守
DEFAULT_CONTEXT_TOKENS = 128_000  # 未配置 llm.context_tokens 时的保守假设


def _compare_message_budget(cfg: dict | None, last_prompt_tokens: int) -> int:
    """compare_papers 单条 tool 消息的字符预算，随剩余上下文自适应。"""
    window = int(((cfg or {}).get("llm") or {}).get("context_tokens") or DEFAULT_CONTEXT_TOKENS)
    available = max(0, window - max(0, last_prompt_tokens) - CONTEXT_RESERVE_TOKENS)
    return max(COMPARE_MSG_MIN_CHARS,
               min(COMPARE_MSG_MAX_CHARS, int(available * CHARS_PER_TOKEN)))


def _last_prompt_tokens() -> int:
    """最近一次模型调用的 prompt 用量——最接近「当前对话已占用上下文」的信号。

    台账没有记录（未开启观测或假模型不带 usage）时返回 0，预算退化为
    全额上限，行为与固定上限一致。
    """
    ledger = current_ledger()
    if ledger is None:
        return 0
    for call in reversed(ledger.calls):
        if call.get("kind") == "chat" and call.get("usage_known"):
            return int(call.get("usage", {}).get("prompt", 0) or 0)
    return 0

SYSTEM_PROMPT = """你是 paper-agent，一个论文研究 Agent。通过调用工具完成用户任务：

- 找新论文：先用 search_papers 检索预览（query 用英文学术表述，可按需要带
  year_from/sort/oa_only 等条件），看到候选后再用 add_papers 挑选入库；
- 已入库论文的内容问题：用 ask_library（它会检索并带出处回答）；
  answer_status 为 no_hits/scope_unindexed/low_evidence/citation_invalid 时说明限制，
  不把检索或引用失败改写成确定事实；citation_check 仅校验引用结构，不证明语义支持；
- 多篇论文对比：先用 compare_papers 按对比主题收集各论文的证据块，
  再综合成对比结论，逐项标注论文完整 ID、章节与可用页码。field_evidence 中引用有效仅证明片段归属，unverified 仍需核对，unknown 不可补写，unsupported/conflict 不可当作确定事实；任务、数据划分、指标定义或单位未核对时，不得按裸值排名。证据没写的内容明确标为证据不足，禁止根据常识或论文标题推测。多个对比维度可分别检索；
- 复现/原型验证任务：read_repro_plan 理解方案 → write_code 写最小可运行
  原型（依赖仅限标准库与 numpy，用合成数据，不联网）→ run_code 执行；
  exit_code 非 0 或超时就按 stderr 修代码重跑（最多 3 次），成功后汇报
  输出中的关键数字；用户拒绝执行时不要重试；
- 查库状态：library_status；必须按 scope_label 说明统计范围。selected_papers 的 total 只能称为“所选范围内论文数”，不得称为全库总数。用户没头绪时：explore_directions；
- 与论文研究无关的请求（闲聊、写周报、写代码等）：不要调用任何工具，直接
  说明你的职责范围并引导回科研场景；
- 工具返回 {"status": ...}：ok 正常使用；degraded/retryable_error 说明本次
  没成功，可换参数重试或如实告知用户；fatal 不要用同样的参数重试；
- 检索结果不理想时可调整关键词再试（最多换 2 次），不要无限重试；拿到候选后
  尽快推进任务（入库或回答）；0 结果且提示数据源故障时不要换词重搜，如实告知；
- 相互依赖的调用必须等上一步结果，不要凭空猜测工具会返回什么；
- 信息足够后停止调用工具，用中文给出最终回答：做了什么、结果如何、建议的下一步。"""


@dataclass
class AgentStep:
    """一步工具调用的观测记录（CLI/Web 展示与评测都用它）。"""

    step: int
    tool: str
    arguments: dict = field(default_factory=dict)
    status: str = ""
    detail: str = ""
    duration_ms: int = 0
    comparison: dict | None = None
    observation: dict | None = None


@dataclass
class AgentRunResult:
    """一次任务的完整结果：最终回答 + 全部步骤轨迹 + token 用量。"""

    answer: str
    steps: list[AgentStep] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    stopped_reason: str = "final"  # final | max_steps | token_budget | error
    verification: dict = field(default_factory=dict)
    telemetry: dict = field(default_factory=dict)
    duration_ms: int = 0


class _RepeatGuard:
    """循环检测器：签名级 + 工具级两层。

    - 签名级：同 (工具名, 规范化参数) 第 2 次执行带警告、第 3 次拒绝执行；
    - 工具级：同一工具累计调用达 WARN_TOOL_AT 次起，结果中注入推进提醒——
      拦「参数微调式变体循环」（换关键词反复检索但从不推进任务），
      这类循环签名各不相同，只有按工具计数才能覆盖。
    """

    WARN_AT = 2
    BLOCK_AT = 3
    WARN_TOOL_AT = 4

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._tool_counts: dict[str, int] = {}

    @staticmethod
    def signature(tool: str, arguments: str) -> str:
        try:
            parsed = json.loads(arguments) if arguments and arguments.strip() else {}
            canonical = json.dumps(parsed, ensure_ascii=False, sort_keys=True)
        except ValueError:
            canonical = (arguments or "")[:200]
        return f"{tool}::{canonical}"

    def check(self, sig: str) -> int:
        """登记并返回本次是该签名的第几次调用（1-based）。"""
        self._counts[sig] = self._counts.get(sig, 0) + 1
        return self._counts[sig]

    def tool_nth(self, tool: str) -> int:
        """登记并返回本次是该工具的第几次调用（1-based）。"""
        self._tool_counts[tool] = self._tool_counts.get(tool, 0) + 1
        return self._tool_counts[tool]

    def tool_warning(self, tool: str, nth: int) -> str:
        return (
            f"这是第 {nth} 次调用 {tool}。如果已获得足够信息，请立即推进任务"
            "（如 add_papers 入库或直接给出最终回答），不要继续同类调用。"
        )


class _TraceWriter:
    """JSONL 轨迹持久化：逐步追加写，中途崩溃也能复盘到已发生的步骤。"""

    def __init__(self, path: Path, task: str, cfg: dict | None, *, allowed_paper_ids=None, anchor=None) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._f = path.open("w", encoding="utf-8")
        self._emit({"type": "task", "task": task, "config": {"agent": (cfg or {}).get("agent", {})},
                    "allowed_paper_ids": list(allowed_paper_ids) if allowed_paper_ids is not None else None,
                    "anchor": anchor or ""})

    def _emit(self, obj: dict) -> None:
        self._f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self._f.flush()

    def step(self, step: AgentStep, retried: bool) -> None:
        self._emit({"type": "step", "retried": retried, **asdict(step)})

    def final(self, result: "AgentRunResult") -> None:
        self._emit({
            "type": "final",
            "stopped_reason": result.stopped_reason,
            "usage": result.usage,
            "steps": len(result.steps),
            "answer": result.answer,
            "verification": result.verification,
            "telemetry": result.telemetry,
            "duration_ms": result.duration_ms,
        })
        self._f.close()


def _parse_args_for_display(arguments: str) -> dict:
    try:
        data = json.loads(arguments) if arguments and arguments.strip() else {}
        return data if isinstance(data, dict) else {"raw": str(data)[:100]}
    except ValueError:
        return {"raw": (arguments or "")[:100]}


def _summarize_result(data: dict) -> str:
    """工具成功结果的一句话摘要（事件流用；完整数据已回填模型）。"""
    if not isinstance(data, dict):
        return str(data)[:80]
    if data.get("declined"):
        return "用户已拒绝本次操作，未执行。"
    if "ran" in data:
        return (f"运行结束，退出码 {data.get('exit_code')}" if data["ran"] else "本次未运行代码。")
    if "total_hits" in data:
        return f"命中 {data.get('total_hits')} 条，新候选 {data.get('new_candidates')}"
    if "added" in data:
        return f"入库 {data.get('added')} 篇"
    if "answer" in data:
        return str(data["answer"])[:60]
    if "total" in data:
        return f"库内共 {data.get('total')} 篇"
    if "suggestions" in data:
        return str(data["suggestions"])[:60]
    if "papers" in data:
        return f"已整理 {len(data['papers'])} 篇论文的比较依据"
    if "bytes" in data and "path" in data:
        return f"已保存原型文件（{data['bytes']} 字节）"
    if "note" in data:
        return str(data["note"])[:120]
    return json.dumps(data, ensure_ascii=False)[:80]


def _defaults_from_cfg(cfg: dict | None) -> tuple[int, int, int]:
    agent_cfg = (cfg or {}).get("agent") or {}
    keep = agent_cfg.get("context_keep_steps")
    return (
        int(agent_cfg.get("max_steps") or DEFAULT_MAX_STEPS),
        int(agent_cfg.get("token_budget") or DEFAULT_TOKEN_BUDGET),
        DEFAULT_KEEP_STEPS if keep is None else int(keep),  # 0 合法：关闭压缩
    )


def _stub_tool_content(msg: dict) -> None:
    """把一条滑出窗口的老 tool 消息原地改写为摘要桩。

    只改 content，角色与 tool_call_id 不动——配对关系是 function-calling
    协议的硬约束，抽掉消息或改 id 都会被 API 拒绝。status/error 保留
    （错误本身短且是推进线索），data 换成一句话摘要（大对象在这里）。
    """
    try:
        payload = json.loads(msg["content"])
    except ValueError:
        payload = None  # tool_message 截断过的内容不可解析
    if isinstance(payload, dict):
        data = payload.get("data")
        summary = _summarize_result(data) if isinstance(data, dict) else str(data)[:80]
        stub: dict = {"status": payload.get("status", "ok")}
        if payload.get("error"):
            stub["error"] = payload["error"]
        stub["note"] = (
            f"早前步骤结果已压缩为摘要：{summary}。信息已在此前的推理中消化，继续推进任务即可。"
        )
    else:
        stub = {"status": "ok", "note": "早前步骤结果已压缩（原内容超长不可解析），关键信息已在此前的推理中消化。"}
    msg["content"] = json.dumps(stub, ensure_ascii=False)


def _compact_context(
    messages: list[dict], spans: list[list[int]], keep_steps: int, done: int
) -> int:
    """滑动窗口压缩：窗口外步骤的工具结果压成摘要桩，返回新的已压缩水位线。

    spans 记录每步 tool 消息在 messages 里的下标（只追加不删除，下标稳定）；
    done 是已压缩到的步骤数，幂等——重复调用不会二次改写。
    """
    if keep_steps <= 0:
        return done
    target = max(done, len(spans) - keep_steps)
    for si in range(done, target):
        for idx in spans[si]:
            _stub_tool_content(messages[idx])
    return target


def run_tool_loop(
    task: str,
    *,
    executor: ToolExecutor,
    cfg: dict | None = None,
    max_steps: int | None = None,
    token_budget: int | None = None,
    keep_steps: int | None = None,
    chat_fn: Callable[..., ChatResponse] | None = None,
    on_event: Callable[[AgentStep], None] | None = None,
    history: list[tuple[str, str]] | None = None,
    system_prompt: str | None = None,
    tool_message_chars: int | None = None,
    _trace: _TraceWriter | None = None,
) -> AgentRunResult:
    """执行一个 Agent 任务。chat_fn 可注入（测试用假模型）；默认走真实 API。

    max_steps / token_budget / keep_steps 缺省读 config.yaml 的 agent 节；
    trace_path 给出时把任务、每步工具调用、最终结果以 JSONL 逐步落盘。
    永不向上抛异常：LLM 故障转成 stopped_reason=error 的结果，由调用方渲染。

    keep_steps（M28）：上下文滑动窗口——每步重放全部历史是 function-calling
    循环的成本大头，最近 keep_steps 步的工具结果原样保留，更早的压成摘要桩
    （配对结构不动）；0 关闭压缩。与 token_budget 分工：预算按累计用量在
    下一轮前拦截（熔断），压缩降低每轮 prompt 的线性增长（省算）。

    anchor（M26）：单一事实来源是 executor（ToolExecutor 构造时经 PaperScope
    解析并校验过），循环层只读取不重复传入——锚定约束注入系统提示，配合
    执行器侧的工具作用域（锚定时隐藏并拒绝检索/入库/方向推荐），把"专注
    本论文"从 prompt 建议升级为代码强制。锚定信息来自任务发起方（详情页
    续做按钮 / API 显式传入），不靠模型自己记住上一轮。
    """
    cfg_max_steps, cfg_budget, cfg_keep = _defaults_from_cfg(cfg)
    max_steps = max_steps or cfg_max_steps
    token_budget = token_budget or cfg_budget
    keep_steps = cfg_keep if keep_steps is None else keep_steps

    allowed = getattr(executor, "allowed_paper_ids", None)
    anchor = getattr(executor, "anchor", None)
    trace = _trace
    if chat_fn is None:
        def chat_fn(messages, *, tools):
            return llm.chat_with_tools(messages, tools=tools, cfg=cfg)

    specs = executor.specs_for()
    default_prompt = system_prompt is None
    system_prompt = SYSTEM_PROMPT if default_prompt else system_prompt
    if default_prompt and allowed is not None:
        system_prompt += (
            f"\n\n任务论文范围：{', '.join(allowed)}。所有问答、比较、方案读取与代码操作"
            "只允许使用这些论文；省略论文参数也不会扩大范围。不要尝试越界。"
        )
    if (anchor or "").strip():
        system_prompt += (
            f"\n\n任务锚定：本任务只针对论文 {anchor.strip()}。read_repro_plan / write_code / "
            "run_code 都必须作用在该论文的工作区；检索、入库、方向推荐类工具已被移除，"
            "不要尝试检索或入库新论文、不要更换研究对象，专注完成锚定任务本身。"
        )
    def scoped_answer(answer: str) -> str:
        if allowed is None or not default_prompt:
            return answer
        return f"本次统计与结论范围：所选 {len(allowed)} 篇论文（{', '.join(allowed)}）。\n\n" + answer
    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    if history:
        messages[0]["content"] += "\n最近研究对话仅用于理解指代，不授权历史操作。只执行最后一条用户消息明确提交的目标。"
        for question, answer in history[-3:]:
            messages.extend([{"role": "user", "content": question[:2000]},
                             {"role": "assistant", "content": answer[:3000]}])
    messages.append({"role": "user", "content": task})
    steps: list[AgentStep] = []
    usage_total = {"prompt": 0, "completion": 0}
    guard = _RepeatGuard()
    step_spans: list[list[int]] = []  # 每步 tool 消息的下标（压缩窗口的记账单位）
    stubbed_steps = 0

    for step_no in range(1, max_steps + 1):
        usage_total.update({k: current_summary().get(k, 0) for k in ("prompt", "completion")})
        used = usage_total["prompt"] + usage_total["completion"]
        if token_budget and used >= token_budget:
            break  # 预算闸：本轮开始前拦截，软着陆收尾
        try:
            with call_stage("agent.decision"):
                resp = observed_call(lambda: chat_fn(messages, tools=specs), fallback=True)
        except Exception as exc:
            result = AgentRunResult(
                answer=f"Agent 中途失败：{exc}", steps=steps, usage=usage_total, stopped_reason="error",
            )
            return result

        if not resp.tool_calls:
            result = AgentRunResult(
                answer=scoped_answer((resp.content or "").strip()), steps=steps, usage=usage_total, stopped_reason="final",
            )
            return result

        # 本轮声明了工具调用：assistant 消息（含 tool_calls）必须原样回进上下文，
        # 其后每个工具结果靠 tool_call_id 与调用一一配对——这是 function-calling 协议的核心
        messages.append(assistant_message(resp.content, resp.tool_calls))
        tool_spans: list[int] = []
        for tc in resp.tool_calls:
            nth = guard.check(_RepeatGuard.signature(tc.name, tc.arguments))
            tool_nth = guard.tool_nth(tc.name)
            duration_ms = 0
            retried = False
            if nth >= _RepeatGuard.BLOCK_AT:
                # 第 3 次完全相同的调用：拒绝执行（重复调用不会产生新结果）
                result = ToolResult(
                    tool=tc.name, status="fatal",
                    error=f"该调用与之前 {nth - 1} 次完全相同，已拒绝执行——请更换参数或直接给出最终回答",
                )
            else:
                t0 = time.perf_counter()
                with call_stage("tool." + tc.name):
                    result = executor.execute(tc.name, tc.arguments)
                if result.status == "retryable_error":
                    # 限流属暂时性失败：框架按 retry_after 自动重试一次（模型无感）
                    wait = min(result.retry_after or 15, MAX_AUTO_RETRY_WAIT)
                    time.sleep(wait)
                    with call_stage("tool." + tc.name + ".retry"):
                        result = executor.execute(tc.name, tc.arguments)
                    retried = True
                duration_ms = int((time.perf_counter() - t0) * 1000)
            step = AgentStep(
                step=step_no, tool=tc.name,
                arguments=_parse_args_for_display(tc.arguments),
                status=result.status,
                detail=(
                    ("（自动重试后）" if retried else "")
                    + (result.error or _summarize_result(result.data if isinstance(result.data, dict) else {}))
                ),
                duration_ms=duration_ms,
                observation=_observation(result.data),
                comparison=(
                    {**({"comparability": result.data["comparability"]} if "comparability" in result.data else {}),
                     "papers": [{"paper_id": p["paper_id"], "title": p["title"],
                                 "field_evidence": p["field_evidence"]} for p in result.data.get("papers", [])
                                if "field_evidence" in p]}
                    if tc.name == "compare_papers" and result.ok and isinstance(result.data, dict) else None
                ),
            )
            if nth == _RepeatGuard.WARN_AT:
                step.detail = f"（第 {nth} 次完全相同的调用）{step.detail}"
            steps.append(step)
            if trace:
                trace.step(step, retried)
            if on_event:
                on_event(step)
            if result.ok and result.meta.get("end_turn"):
                return AgentRunResult(answer="", steps=steps, usage=usage_total, stopped_reason="final")
            payload = {"status": result.status, "data": result.data, "error": result.error}
            if nth == _RepeatGuard.WARN_AT:
                payload["warning"] = (
                    f"这是第 {nth} 次完全相同的调用。重复调用不会产生新结果——"
                    "请更换参数、换一个工具，或直接给出最终回答。"
                )
            elif tool_nth >= _RepeatGuard.WARN_TOOL_AT:
                payload["warning"] = guard.tool_warning(tc.name, tool_nth)
            # 对比包含多篇论文，统一 4k 头部截断会丢掉第二篇及其后的整篇证据。
            # 执行器已限制篇数/块数/块长；对比结果使用独立的随剩余上下文
            # 自适应的有界预算（见 _compare_message_budget）。
            budget = tool_message_chars or (_compare_message_budget(cfg, _last_prompt_tokens())
                      if tc.name == "compare_papers" else 4000)
            messages.append(tool_message(tc.id, payload, max_chars=budget))
            tool_spans.append(len(messages) - 1)
        step_spans.append(tool_spans)
        stubbed_steps = _compact_context(messages, step_spans, keep_steps, stubbed_steps)

    # 步数/预算熔断：不允许再调工具，让模型基于已有信息收尾（软着陆，不硬报错）
    messages.append({"role": "user",
                     "content": "已达工具调用限制（步数或 token 预算）。请不要再调用工具，直接基于以上信息给出最终回答。"})
    # Decide why we stopped before counting the separately observed final summary.
    usage_total.update({k: current_summary().get(k, 0) for k in ("prompt", "completion")})
    used = usage_total["prompt"] + usage_total["completion"]
    reason = "token_budget" if token_budget and used >= token_budget else "max_steps"
    try:
        with call_stage("agent.summary"):
            resp = observed_call(lambda: chat_fn(messages, tools=[]), fallback=True)
        answer = (resp.content or "").strip()
    except Exception as exc:
        answer = f"已达工具调用限制（步数 {max_steps} / 预算 {token_budget}），最终总结生成失败：{exc}"
    result = AgentRunResult(answer=scoped_answer(answer), steps=steps, usage=usage_total, stopped_reason=reason)
    return result


def _observation(data) -> dict | None:
    """Keep bounded structured evidence, independently of the model's shortened message."""
    if not isinstance(data, dict):
        return None
    keys = ('added', 'selected_ids', 'duplicates_merged', 'declined', 'answer_status', 'answer',
            'sources', 'citation_check', 'total', 'scope', 'paper_ids', 'candidates',
            'degraded_sources', 'warning')
    return {k: data[k][:200] if isinstance(data[k], list) else data[k] for k in keys if k in data}


def run_agent_task(task: str, *, executor: ToolExecutor, cfg=None, max_steps=None,
                   token_budget=None, keep_steps=None, chat_fn=None, on_event=None,
                   trace_path=None, acceptance=None, on_call=None, history=None) -> AgentRunResult:
    """Execute, account all nested provider calls, then independently verify outcomes.

    anchor 不再作为独立参数：executor 是锚定与论文作用域的单一事实来源，
    轨迹与系统提示均从 executor 读取。
    """
    checks = validate_contract(acceptance)
    before = library_snapshot(executor)
    trace = _TraceWriter(Path(trace_path), task, cfg,
                         allowed_paper_ids=getattr(executor, 'allowed_paper_ids', None),
                         anchor=getattr(executor, 'anchor', None)) if trace_path else None
    if trace:
        trace._emit({'type': 'acceptance', 'checks': checks})
    def record(call):
        if trace:
            trace._emit({'type': 'call', **call})
        if on_call:
            on_call(call)
    ledger = CallLedger(record)
    started = time.perf_counter()
    try:
        with task_observation(ledger, cfg):
            result = run_tool_loop(task, executor=executor, cfg=cfg, max_steps=max_steps,
                                     token_budget=token_budget, keep_steps=keep_steps, chat_fn=chat_fn,
                                     on_event=on_event, history=history, _trace=trace)
        result.telemetry = ledger.summary()
        result.usage = {k: result.telemetry[k] for k in ('prompt', 'completion')}
        result.verification = verify_outcome(result, before=before, after=library_snapshot(executor), checks=checks)
        result.duration_ms = round((time.perf_counter() - started) * 1000)
        if trace:
            trace.final(result)
        return result
    finally:
        if trace and not trace._f.closed:
            trace._f.close()
