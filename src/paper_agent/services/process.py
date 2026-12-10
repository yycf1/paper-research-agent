"""单篇全链处理服务：download → parse → experiment → report → index，按状态断点续跑。

与 pipeline 的批量扫描不同，这里指定一篇论文从当前状态推进到 indexed；
每一步失败即停并保留 error（前端可重试），语义与 CLI 各命令一致。

状态转移规则统一在 services/lifecycle（此前本文件、cli/ingest、graph/pipeline
三处各自实现，守卫阈值与修复路径漂移）。本模块只负责三件事：串起阶段顺序、
把 StageResult 翻译成前端 stages 列表、progress 回调在每次状态变化时被调用——
API 层把它接到 job.result 的原地更新上，前端轮询立刻可见。实验结构与精读报告
拆为两个独立阶段展示，且 experiment.json 支持产物级复用：报告失败重试不重复
提取有效结构。
"""

from __future__ import annotations

import time
from typing import Callable

from paper_agent.library import Library
from paper_agent.services import lifecycle
from paper_agent.services.locks import paper_lock

STAGE_LABELS = {
    "download": "下载全文",
    "parse": "解析文本",
    "experiment": "提取实验结构",
    "report": "生成精读报告",
    "index": "向量索引",
}


def process_paper(sid: str, cfg: dict, lib: Library, *, progress: Callable | None = None) -> dict:
    with paper_lock(lib, sid):
        return _process_paper(sid, cfg, lib, progress=progress)


def _process_paper(sid: str, cfg: dict, lib: Library, *, progress: Callable | None = None) -> dict:
    """把一篇论文从当前状态推进到 indexed，返回阶段记录与最终状态。

    progress(stages) 在每次阶段状态变化时被调用（stages 为完整列表快照，
    元素含 stage/label/status/detail/duration_ms）；缺省 None 保持静默。
    """
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    out: dict = {"source_id": sid, "title": rec.paper.title, "stages": []}
    stages = out["stages"]
    _t0 = 0.0  # 当前阶段起始时刻（阶段顺序执行，单变量即可）

    def _notify() -> None:
        if progress is not None:
            progress(stages)

    def _stage(key: str) -> dict:
        nonlocal _t0
        _t0 = time.monotonic()
        st = {"stage": key, "label": STAGE_LABELS[key], "status": "running",
              "detail": "", "duration_ms": 0}
        stages.append(st)
        _notify()
        return st

    def _end(st: dict, status: str, detail: str = "") -> None:
        st["status"] = status
        st["detail"] = detail
        st["duration_ms"] = int((time.monotonic() - _t0) * 1000)
        _notify()

    def _run(key: str, stage_fn: Callable[[], lifecycle.StageResult]) -> bool:
        """跑一个阶段并写进度记录；返回是否应终止后续阶段（failed）。"""
        st = _stage(key)
        try:
            result = stage_fn()
        except RuntimeError as exc:
            # 环境问题（缺 API Key 等）只会从 analyze 阶段传播；按单篇失败落账
            lib.set_status(sid, "parsed", error=f"分析失败：{exc}"[:500])
            _end(st, "failed", str(exc)[:200])
            out["final_status"] = lib.get(sid).status
            return True
        if result.status == "failed":
            _end(st, "failed", result.detail)
            out["final_status"] = lib.get(sid).status
            return True
        _end(st, "skipped" if result.status == "skipped" else "ok", result.detail)
        return False

    # 1. 下载（download_failed 也重走下载：失败重试是断点续跑的一部分）
    if _run("download", lambda: lifecycle.stage_download(sid, cfg, lib)):
        return out
    # 2. 解析
    if _run("parse", lambda: lifecycle.stage_parse(sid, cfg, lib)):
        return out
    # 3+4. 知识提取：实验结构与精读报告拆为两个阶段展示，各自失败各自停
    rec = lib.get(sid)
    exp_cur, rep_ok = lifecycle.analysis_state(sid, cfg, lib)
    if rec.status in ("analyzed", "indexed") and exp_cur and rep_ok:
        st = _stage("experiment")
        _end(st, "skipped", "已分析")
        st = _stage("report")
        _end(st, "skipped", "已分析")
    else:
        if _run("experiment", lambda: lifecycle.stage_experiment(sid, cfg, lib)):
            return out
        if _run("report", lambda: lifecycle.stage_report(sid, cfg, lib)):
            return out
    # 5. 索引（indexed 严格表示「分析+索引都完成」，推进规则在 stage_index）
    _run("index", lambda: lifecycle.stage_index(sid, cfg, lib, mode="fulltext"))
    out["final_status"] = lib.get(sid).status
    return out
