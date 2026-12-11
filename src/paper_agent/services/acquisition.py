"""仅下载明确选择的论文；不解析、不调用模型，不扫描文献库补下载。

批量下载按 pipeline.download_workers 有界并发（默认 3，钳制 1~6）：单篇内部
已有 12 次请求预算与限流退避，篇间并发只提高吞吐不放大单篇请求量。冷却中的
论文（见 download_policy）直接跳过不烧请求；失败账（次数/原因代码）落库，
供「需手动补充」判定与前端定向引导。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from paper_agent import paths
from paper_agent.download import download_pdf
from paper_agent.library import Library, PaperRecord
from paper_agent.services.download_policy import cooldown_remaining, needs_manual_supplement
from paper_agent.services.locks import paper_lock
from paper_agent.services.library_ops import validate_document, UnsupportedFormat

_ACTIONS = {
    "no_link": "可给此记录上传 PDF/DOCX，或重新检索以补充来源链接",
    "authorization": "来源要求授权；请通过合法访问渠道取得全文后上传到此记录",
    "access_denied": "来源拒绝访问；可稍后重试，或手动取得全文后上传到此记录",
    "not_found": "全文地址失效；可重新检索补充链接，或上传全文",
    "rate_limited": "来源暂时限流，请等待后重试未完成项",
    "network": "检查网络或代理后重试未完成项",
    "non_pdf": "来源返回网页或验证页；请取得真实 PDF 后上传到此记录",
    "invalid_pdf": "下载内容损坏或不可读取；请更换全文文件",
    "metadata_unavailable": "开放副本查询不可用；若为 OpenAlex，请检查 API Key 与额度后重试",
    "local_io": "检查本地存储空间及目录权限后重试",
}

MAX_WORKERS = 6


def download_workers(cfg: dict) -> int:
    """并发下载线程数：pipeline.download_workers，缺省 3，钳制 1~MAX_WORKERS。"""
    raw = (cfg.get("pipeline") or {}).get("download_workers", 3)
    try:
        return max(1, min(MAX_WORKERS, int(raw)))
    except (TypeError, ValueError):
        return 3


def run_download_batch(cfg: dict, records: list[PaperRecord], handle, *, connect) -> None:
    """并发执行单篇下载任务 handle(record, thread_lib)。

    connect 返回新 Library 连接；每个 worker 线程通过 connect 持有一个独立
    连接（连接不跨线程共享，见 library.py 初始化注释），从调用方账本路径派生
    而不是从 cfg 重开——两者允许不一致（测试与自定义部署）。workers=1 时退化
    为当前线程串行。handle 内部的异常应自行处理；此处不吞异常以免静默丢失败。
    """
    workers = download_workers(cfg)
    if workers <= 1 or len(records) <= 1:
        lib = connect()
        try:
            for rec in records:
                handle(rec, lib)
        finally:
            lib.close()
        return
    local = threading.local()
    created: list[Library] = []
    guard = threading.Lock()

    def thread_lib() -> Library:
        lib = getattr(local, "lib", None)
        if lib is None:
            lib = connect()
            local.lib = lib
            with guard:
                created.append(lib)
        return lib

    def wrapped(rec: PaperRecord) -> None:
        handle(rec, thread_lib())

    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            list(executor.map(wrapped, records))
    finally:
        with guard:
            for lib in created:
                try:
                    lib.close()
                except Exception:
                    pass


def _fmt_remaining(wait: timedelta) -> str:
    minutes = wait.total_seconds() / 60
    if minutes < 60:
        return f"约 {minutes:.0f} 分钟"
    if minutes < 60 * 24:
        return f"约 {minutes / 60:.1f} 小时"
    return f"约 {minutes / 60 / 24:.1f} 天"


def download_selected_papers(ids: list[str], cfg: dict, lib: Library, result: dict,
                             *, purge_ids: set[str] | None = None,
                             bypass_cooldown: bool = False) -> dict:
    """批量下载全文。purge_ids 里的记录若没拿到全文就整条删掉。

    purge_ids 只应包含「本次入库刚新建」的记录：库里原有的记录无论如何都不删，
    否则一次批量下载失败会把用户既有文献一起冲掉。bypass_cooldown 供显式重试
    （用户点击）绕过冷却；首轮批量下载遵守冷却跳过，不烧注定失败的请求。
    """
    purge_ids = purge_ids or set()
    items = [{"source_id": sid, "title": "", "status": "pending", "detail": "等待下载"}
             for sid in dict.fromkeys(ids)]
    state = threading.Lock()

    def publish() -> None:
        snapshot = None
        with state:
            snapshot = {"total": len(items),
                        "completed": sum(row["status"] not in {"pending", "running"} for row in items),
                        "items": [dict(row) for row in items]}
        result.update(snapshot)

    def mark_manual(item: dict, rec: PaperRecord) -> None:
        needed, reason = needs_manual_supplement(rec)
        if needed:
            item.update(needs_manual=True, manual_reason=reason)

    def handle(item: dict, wlib: Library) -> None:
        sid = item["source_id"]
        with paper_lock(wlib, sid):
            record = wlib.get(sid)
            if record is None:
                item.update(status="missing", detail="文献信息已被移除，未下载")
                publish()
                return
            item["title"] = record.paper.title
            cached = bool(record.pdf_path and Path(record.pdf_path).is_file())
            if cached:
                try:
                    validate_document(Path(record.pdf_path))
                except UnsupportedFormat:
                    cached = False
            if cached:
                item.update(status="already_saved", detail="本地已有全文，跳过重复下载")
                publish()
                return
            if not record.paper.pdf_urls and record.paper.source not in {"openalex", "arxiv"} and not record.paper.doi:
                if sid in purge_ids:
                    wlib.delete(sid)
                    item.update(status="dropped", failure_kind="no_link",
                                detail="没有可下载的开放全文，已不保留该题录（避免留下无原文的空壳）",
                                action=_ACTIONS["no_link"])
                else:
                    item.update(status="no_link", failure_kind="no_link", detail=_ACTIONS["no_link"])
                    mark_manual(item, record)
                publish()
                return
            if not bypass_cooldown:
                wait = cooldown_remaining(record)
                if wait > timedelta(0):
                    item.update(status="cooldown", failure_kind=record.error_code or "",
                                detail=f"距上次失败不足冷却时间（还剩{_fmt_remaining(wait)}），本轮跳过不重复请求",
                                action="可稍后重试未完成项，或手动取得全文后上传到此记录")
                    mark_manual(item, record)
                    publish()
                    return
            item.update(status="running", detail="正在获取全文，可能尝试其他开放副本")
            publish()
            try:
                saved = download_pdf(record.paper, paths.papers_dir(cfg), proxy=cfg.get("proxy", "") or "")
                current = wlib.get(sid)
                if current is None:
                    item.update(status="missing", detail="下载期间文献信息已被移除，未恢复记录")
                else:
                    wlib.set_status(sid, "downloaded", pdf_path=str(saved), error=None)
                    wlib.record_download_attempt(sid, ok=True)
                    item.update(status="saved", detail="全文已保存；尚未自动解析或分析")
            except Exception as exc:
                code = getattr(exc, "code", "download_failed")
                detail = str(exc)[:1500]
                current = wlib.get(sid)
                has_file = bool(current and current.pdf_path and Path(current.pdf_path).is_file())
                if sid in purge_ids and not has_file:
                    # 本次刚入库、又没拿到全文 → 撤掉，不留空壳
                    wlib.delete(sid)
                    item.update(status="dropped", failure_kind=code,
                                detail="全文获取失败，已不保留该题录：" + detail[:400],
                                action=_ACTIONS.get(code, "可重新检索后再试，或手动导入本地文件"),
                                attempts=getattr(exc, "attempts", [])[-12:])
                else:
                    if current:
                        status = "download_failed" if current.status in {"discovered", "download_failed"} else current.status
                        wlib.set_status(sid, status, error=detail)
                        wlib.record_download_attempt(sid, ok=False, code=code)
                        # 判定要基于刚落账的失败次数，重读一次而不是用更新前的 current
                        mark_manual(item, wlib.get(sid) or current)
                    item.update(status="no_link" if code == "no_link" else "failed", failure_kind=code,
                                detail=detail, action=_ACTIONS.get(code, "可重试未完成项，或给此记录上传全文"),
                                attempts=getattr(exc, "attempts", [])[-12:])
            publish()

    publish()
    records = []
    by_sid: dict[str, dict] = {}
    for item in items:
        rec = lib.get(item["source_id"])
        if rec is None:
            with state:
                item.update(status="missing", detail="文献信息已被移除，未下载")
            records.append(None)
        else:
            with state:
                item["title"] = rec.paper.title
            records.append(rec)
        by_sid[item["source_id"]] = item
    publish()
    pending = [(rec, by_sid[rec.paper.source_id]) for rec in records if rec is not None]
    run_download_batch(cfg, [rec for rec, _ in pending],
                       lambda rec, wlib: handle(by_sid[rec.paper.source_id], wlib),
                       connect=lambda: Library(Path(lib.db_path)))
    publish()
    return {}
