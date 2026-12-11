"""文献生命周期命令：search / download / add / parse / analyze / index。

单篇状态转移规则统一在 services/lifecycle（此前本文件持有第三份规则副本，
min_chars 守卫与修复路径以字面量形式漂移）；命令只做「解析参数 → 筛目标 →
调阶段函数 → 渲染结果」，批处理策略（目标筛选、错误粒度、token 汇总）留在本层。
"""

from __future__ import annotations

import threading
from pathlib import Path

import typer
from rich.table import Table

from paper_agent.cli.core import (
    FAIL,
    OK,
    WARN,
    _data_dir,
    _library,
    _parsed_dir,
    _print_papers,
    _resolve,
    app,
    console,
)
from paper_agent.config import load_config
from paper_agent.download import safe_dirname
from paper_agent.llm import chat
from paper_agent.services import lifecycle
from paper_agent.services.acquisition import download_workers, run_download_batch
from paper_agent.services.download_policy import cooldown_remaining, needs_manual_supplement
from paper_agent.services.search import ingest_papers, search_sources


@app.command()
def search(
    query: str = typer.Argument(..., help="检索关键词（支持中英文，自动优化为英文检索词）"),
    source: str = typer.Option(
        "openalex,europepmc,arxiv", "--source", "-s", help="逗号分隔的数据源"
    ),
    max: int = typer.Option(10, "--max", "-m", min=1, help="每源返回条数上限"),
    year_from: int | None = typer.Option(None, "--year-from", help="只保留该年份及以后"),
    year_to: int | None = typer.Option(None, "--year-to", help="只保留该年份及以前"),
    field: str = typer.Option(
        "all", "--in", help="关键词匹配范围：all / title / abstract"
    ),
    author: str = typer.Option("", "--author", help="按作者过滤（模糊匹配）"),
    sort_key: str = typer.Option(
        "relevance", "--sort", help="排序：relevance / citations / newest"
    ),
    min_citations: int | None = typer.Option(None, "--min-citations", min=0, help="最低被引数"),
    oa_only: bool = typer.Option(False, "--oa", help="只保留有全文可下载的结果"),
    raw: bool = typer.Option(False, "--raw", help="跳过查询优化，原样直搜"),
    ingest: bool = typer.Option(False, "--ingest", help="全部候选直接入库（旧的全自动行为）"),
    pick: str = typer.Option(
        "", "--pick", help="按表格行号入库指定候选，如 --pick 1,3-5（预览表中的 # 列）"
    ),
    tag: str = typer.Option("", "--tag", help="入库分组标签（缺省用检索词）"),
) -> None:
    """检索论文：默认预览不写库（机器找，人挑选）；--ingest 全收，--pick 选收。

    默认先用 LLM 优化查询（中译英、缩写展开、复合需求拆子查询），失败自动降级原样直搜。
    高级条件（--in/--author/--sort/--min-citations/--oa/--year-to）作用于全部数据源。
    """
    cfg = load_config()
    lib = _library(cfg)
    try:
        try:
            preview = search_sources(
                query, lib=lib, cfg=cfg, sources=source,
                max_results=max, year_from=year_from, raw=raw,
                field=field, author=author or None, sort=sort_key,
                min_citations=min_citations, oa_only=oa_only, year_to=year_to,
            )
        except ValueError as exc:
            console.print(f"{FAIL} {exc}")
            raise typer.Exit(code=1) from exc

        plan = preview.plan
        if plan.get("optimized"):
            console.print(
                f"[dim]查询优化：{' / '.join(plan['topics'])}"
                + (f"（{plan['year_from']} 年起）" if plan.get("year_from") else "")
                + "[/dim]"
            )
        for note in preview.notes:
            console.print(f"{WARN} {note}")
        for name, hits in preview.source_hits.items():
            console.print(f"[cyan]{name}[/cyan]：{hits} 条候选")

        label = " / ".join(plan["topics"]) if plan.get("optimized") else query
        fresh = sum(1 for c in preview.candidates if not c.duplicate_of)
        _print_candidates(
            preview.candidates,
            title=f"检索「{label}」：{preview.total_hits} 条候选（新 {fresh}，库内已有 {len(preview.candidates) - fresh}）",
        )

        chosen: list = []
        if pick:
            chosen = _pick_candidates(preview.candidates, pick)
        elif ingest:
            chosen = [c.paper for c in preview.candidates]

        if not chosen:
            console.print(
                "\n预览模式不写库。入库方式：[cyan]--pick 1,3-5[/cyan] 选收、"
                "[cyan]--ingest[/cyan] 全收；或到 Web 界面勾选入库。"
            )
            if preview.total_hits == 0:
                console.print(
                    "没有检索到结果。可以尝试：放宽或去掉 [cyan]--year-from[/cyan]、"
                    "换更通用的关键词、或加 [cyan]--raw[/cyan] 原样直搜。"
                )
            return

        result = ingest_papers(chosen, lib=lib, tag=tag or query)
        if result.new_papers:
            _print_papers(
                result.new_papers,
                title=f"已入库 {len(result.new_papers)} 篇（{result.duplicates} 篇与库内已有重复，仅合并信息）",
            )
            console.print(
                "\n下一步：[cyan]pa download --all[/cyan] 下载 PDF，"
                "随后 [cyan]pa parse --all[/cyan] → [cyan]pa analyze --all[/cyan] → [cyan]pa index --all[/cyan]，"
                "或 [cyan]pa run[/cyan] 一键流水线。"
            )
        else:
            console.print(f"{OK} 候选均已存在于库中（{result.duplicates} 篇重复，仅合并信息）。")
    finally:
        lib.close()


def _print_candidates(candidates, *, title: str) -> None:
    """检索预览表：带行号（供 --pick），库内已有的候选标灰。"""
    table = Table(title=title, show_header=True, header_style="bold")
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("id", style="cyan", no_wrap=True)
    table.add_column("源", no_wrap=True)
    table.add_column("年份", justify="right")
    table.add_column("引用", justify="right")
    table.add_column("PDF", justify="center")
    table.add_column("标题", overflow="fold", max_width=52)
    for i, cand in enumerate(candidates, start=1):
        p = cand.paper
        pdf_mark = "[green]✓[/green]" if p.pdf_urls else "[yellow]仅摘要[/yellow]"
        dup = f"[dim]{p.title}（库内已有）[/dim]" if cand.duplicate_of else p.title
        table.add_row(
            str(i),
            p.source_id.split(":", 1)[1],
            p.source,
            str(p.year or "-"),
            str(p.citations if p.citations is not None else "-"),
            pdf_mark,
            dup,
        )
    console.print(table)


def _pick_candidates(candidates, spec: str) -> list:
    """解析行号表达式（1,3-5）为候选 Paper 列表；越界行号警告跳过。"""
    chosen: list = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            if not (start_s.strip().isdigit() and end_s.strip().isdigit()):
                console.print(f"{WARN} 无法解析行号「{part}」，跳过")
                continue
            lo, hi = int(start_s), int(end_s)
        elif part.isdigit():
            lo = hi = int(part)
        else:
            console.print(f"{WARN} 无法解析行号「{part}」，跳过")
            continue
        if lo > hi:
            lo, hi = hi, lo
        for n in range(lo, hi + 1):
            if 1 <= n <= len(candidates):
                chosen.append(candidates[n - 1].paper)
            else:
                console.print(f"{WARN} 行号 {n} 超出范围（1~{len(candidates)}），跳过")
    # 同一候选可能被区间重叠选中两次；按 source_id 保序去重
    return list({p.source_id: p for p in reversed(chosen)}.values())[::-1]


@app.command()
def download(
    ids: list[str] = typer.Argument(None, help="论文 id（可用 source_id 片段，如 W274... 或 2401.12345）"),
    all: bool = typer.Option(False, "--all", help="下载所有 discovered 状态的论文"),
    limit: int = typer.Option(10, "--limit", "-l", min=1, help="--all 模式的下载上限"),
) -> None:
    """下载论文 PDF（开放获取）；失败标记 download_failed，不中断其余下载。

    已有原文的论文跳过（失败重试除外；要换源重下请先删除条目再重新入库）。
    按 pipeline.download_workers 有界并发；--all 遵守失败冷却（跳过不烧请求），
    显式指定 id 视为用户意图，绕过冷却立即重试。
    """
    cfg = load_config()
    lib = _library(cfg)
    try:
        if all:
            targets = [r for r in lib.list(status="discovered") if r.paper.pdf_urls]
            skipped_no_pdf = sum(1 for r in lib.list(status="discovered") if not r.paper.pdf_urls)
            targets = targets[:limit]
            if skipped_no_pdf:
                console.print(f"{WARN} {skipped_no_pdf} 篇无 OA 全文（仅摘要），自动跳过")
        else:
            targets = _resolve(lib, ids or [])
        if not targets:
            console.print("没有待下载的论文。先用 [cyan]pa search[/cyan] 检索入库。")
            return

        ok = fail = cooldown_n = 0
        guard = threading.Lock()

        def handle(rec, wlib) -> None:
            nonlocal ok, fail, cooldown_n
            sid, p = rec.paper.source_id, rec.paper
            if all and cooldown_remaining(rec).total_seconds() > 0:
                with guard:
                    cooldown_n += 1
                return
            result = lifecycle.stage_download(sid, cfg, wlib)
            with guard:
                if result.status == "ok":
                    console.print(f"{OK} [dim]{sid}[/dim] {p.title[:40]}…（{result.detail}）")
                    ok += 1
                elif result.status == "skipped":
                    console.print(f"{WARN} [dim]{sid}[/dim] {p.title[:40]}…：{result.detail}")
                else:
                    console.print(f"{FAIL} [dim]{sid}[/dim] {p.title[:40]}…：{result.detail[:120]}")
                    fail += 1

        run_download_batch(cfg, targets, handle, connect=lambda: _library(cfg))
        if cooldown_n:
            console.print(f"{WARN} {cooldown_n} 篇处于失败冷却期，本轮跳过（显式指定 id 可绕过冷却重试）")
        console.print(f"\n下载完成：{ok} 成功，{fail} 失败"
                      f"（{download_workers(cfg)} 线程并发；失败项可用同样命令重试）")
        # 判定要基于下载后的最新账本；targets 里的内存记录是下载前的快照
        fresh = [rec for rec in (lib.get(r.paper.source_id) for r in targets) if rec is not None]
        manual = [rec for rec in fresh if needs_manual_supplement(rec)[0]]
        if manual:
            console.print(f"{WARN} {len(manual)} 篇建议手动补充全文（无开放副本或来源拒绝），"
                          f"可用 [cyan]pa add <文件>[/cyan] 导入或在 Web 上传到对应记录：")
            for rec in manual[:5]:
                console.print(f"  · [dim]{rec.paper.source_id}[/dim] {rec.paper.title[:48]}…")
    finally:
        lib.close()


@app.command()
def add(
    paths: list[Path] = typer.Argument(..., exists=True, readable=True, help="本地 PDF/DOCX 文件路径"),
) -> None:
    """导入本地论文（中文文献、已有 PDF 的入口），状态直达 downloaded。

    同一文件重复导入按内容哈希判重，不会产生重复条目。
    """
    from paper_agent.services.library_ops import UnsupportedFormat, import_local_file

    cfg = load_config()
    lib = _library(cfg)
    try:
        for path in paths:
            try:
                rec, is_new = import_local_file(Path(path), cfg=cfg, lib=lib)
            except UnsupportedFormat as exc:
                console.print(f"{FAIL} {Path(path).name}：{exc}")
                continue
            mark = "新导入" if is_new else "已存在（幂等合并）"
            console.print(f"{OK} [dim]{rec.paper.source_id}[/dim] {rec.paper.title}——{mark}，状态 {rec.status}")
    finally:
        lib.close()


@app.command()
def tag(
    ids: list[str] = typer.Argument(..., help="论文 id 片段（可多个）"),
    set_name: str = typer.Option("", "--set", help="把论文归入该分组（组不存在则自动创建）"),
    clear: bool = typer.Option(False, "--clear", help="移出分组（回到未分组）"),
) -> None:
    """主动归类：把论文移入/移出分组（Web 界面的分组管理与此等价）。"""
    if not set_name and not clear:
        console.print(f"{FAIL} 需要 --set <分组名> 或 --clear（二选一）")
        raise typer.Exit(code=1) from None
    if set_name and clear:
        console.print(f"{FAIL} --set 与 --clear 只能二选一")
        raise typer.Exit(code=1) from None
    cfg = load_config()
    lib = _library(cfg)
    try:
        targets = _resolve(lib, ids)
        if not targets:
            console.print("没有匹配的论文。")
            return
        new_tag = None if clear else set_name.strip()
        ok = 0
        for rec in targets:
            sid = rec.paper.source_id
            lib.set_tag(sid, new_tag)
            mark = f"→ 分组「{new_tag}」" if new_tag else "→ 已移出分组"
            console.print(f"{OK} [dim]{sid}[/dim] {rec.paper.title[:36]}… {mark}")
            ok += 1
        console.print(f"\n归类完成：{ok} 篇。")
    finally:
        lib.close()


@app.command()
def parse(
    ids: list[str] = typer.Argument(None, help="论文 id 片段；缺省配合 --all"),
    all: bool = typer.Option(False, "--all", help="解析全部可解析论文（过期产物自动重解析）"),
) -> None:
    """PDF/DOCX → 分节 Markdown（缓存于 data/parsed/{id}/full_text.md）。"""
    cfg = load_config()
    lib = _library(cfg)
    try:
        if ids:
            targets = _resolve(lib, ids)
        elif all:
            # 全生命周期扫描：解析产物过期的 parsed/analyzed/indexed 也会自动重解析
            targets = (lib.list(status="downloaded") + lib.list(status="parsed")
                       + lib.list(status="analyzed") + lib.list(status="indexed"))
        else:
            targets = lib.list(status="downloaded")
        if not targets:
            console.print("没有待解析的论文（downloaded 状态）。")
            return
        ok = fail = 0
        for rec in targets:
            sid, p = rec.paper.source_id, rec.paper
            result = lifecycle.stage_parse(sid, cfg, lib)
            if result.status == "ok":
                console.print(f"{OK} [dim]{sid}[/dim] {p.title[:36]}…（{result.detail}）")
                ok += 1
            elif result.status == "failed":
                console.print(f"{FAIL} [dim]{sid}[/dim] {p.title[:36]}…：{result.detail}")
                fail += 1
        console.print(f"\n解析完成：{ok} 成功，{fail} 失败")
    finally:
        lib.close()


@app.command()
def analyze(
    ids: list[str] = typer.Argument(None, help="论文 id 片段；缺省配合 --all"),
    all: bool = typer.Option(False, "--all", help="分析所有 parsed 状态论文（含修复扫描）"),
) -> None:
    """LLM 知识提取：生成 experiment.json + report.md（状态 analyzed）。

    需要 LLM API Key（.env）。downloaded 未解析的论文会自动先解析；
    analyzed/indexed 中报告缺失或为空的论文（M11 前空回复会写空报告）只重新
    生成报告、不重复提取实验知识，状态不降级——修复/复用规则统一在
    lifecycle.stage_analyze。
    """
    cfg = load_config()
    lib = _library(cfg)
    try:
        if ids:
            targets = _resolve(lib, ids)
        elif all:
            targets = (lib.list(status="parsed") + lib.list(status="analyzed")
                       + lib.list(status="indexed"))
        else:
            targets = []
        if not targets:
            console.print("没有待分析的论文（parsed 状态）。")
            return
        ok = fail = repaired = 0
        total_tokens = 0
        for rec in targets:
            sid, p = rec.paper.source_id, rec.paper
            if rec.status == "downloaded":
                console.print(f"⏳ [dim]{sid}[/dim] {p.title[:36]}… 未解析，自动补跑 parse…")
                result = lifecycle.stage_parse(sid, cfg, lib)
                if result.status != "ok":
                    console.print(f"{FAIL} [dim]{sid}[/dim] {p.title[:36]}…：自动解析失败，{result.detail}")
                    fail += 1
                    continue
            console.print(f"⏳ [dim]{sid}[/dim] {p.title[:36]}… 提取实验知识与精读报告…")
            try:
                result = lifecycle.stage_analyze(sid, cfg, lib, chat_fn=chat)
            except RuntimeError as exc:  # 缺 Key 等配置问题，直接中断
                console.print(f"{FAIL} {exc}")
                raise typer.Exit(code=1) from exc
            if result.status == "failed":
                console.print(f"{FAIL} [dim]{sid}[/dim] {p.title[:36]}…：{result.detail[:160]}")
                fail += 1
                continue
            ok += 1
            total_tokens += result.tokens
            if result.repaired:
                repaired += 1
            extra_conf = f"，{result.low_confidence} 个低置信字段" if result.low_confidence else ""
            console.print(f"{OK} [dim]{sid}[/dim] {p.title[:36]}…（~{result.tokens} tokens{extra_conf}）")
        extra = f"，其中 {repaired} 篇仅补报告" if repaired else ""
        console.print(
            f"\n分析完成：{ok} 成功，{fail} 失败，共用约 {total_tokens} tokens{extra}"
            f"（产物在 data/knowledge/ 下）"
        )
    finally:
        lib.close()


@app.command()
def plan(
    ids: list[str] = typer.Argument(..., help="论文 id 片段（须已分析，experiment.json 存在）"),
    force: bool = typer.Option(False, "--force", "-f", help="已存在复现方案时重新生成"),
) -> None:
    """复现规划：experiment.json + 复现资产 → repro_plan.md（二期复现链第一步）。

    产出「复现目标 / 资产评估 / 环境搭建 / 实施步骤 / 指标比对 / 风险缺口」，
    只做规划不执行代码；不改变论文生命周期状态。
    """
    from paper_agent.services.repro import generate_repro_plan, repro_plan_path

    cfg = load_config()
    lib = _library(cfg)
    try:
        targets = _resolve(lib, ids)
        if not targets:
            console.print("没有匹配的论文。")
            return
        ok = fail = skip = 0
        total_tokens = 0
        for rec in targets:
            sid = rec.paper.source_id
            out = repro_plan_path(cfg, sid)
            if out.exists() and not force:
                console.print(f"{WARN} [dim]{sid}[/dim] 已有复现方案（--force 重新生成）：{out}")
                skip += 1
                continue
            try:
                console.print(f"⏳ [dim]{sid}[/dim] {rec.paper.title[:36]}… 生成复现方案…")
                _plan, usage = generate_repro_plan(sid, cfg=cfg, lib=lib)
                tokens = usage["prompt"] + usage["completion"]
                total_tokens += tokens
                console.print(f"{OK} [dim]{sid}[/dim] {rec.paper.title[:36]}…（~{tokens} tokens）→ {out}")
                ok += 1
            except ValueError as exc:
                console.print(f"{FAIL} [dim]{sid}[/dim] {exc}")
                fail += 1
            except Exception as exc:
                console.print(f"{FAIL} [dim]{sid}[/dim] {str(exc)[:160]}")
                fail += 1
        extra = f"，{skip} 篇跳过" if skip else ""
        console.print(f"\n复现规划完成：{ok} 成功，{fail} 失败{extra}，共约 {total_tokens} tokens")
    finally:
        lib.close()


@app.command()
def index(
    ids: list[str] = typer.Argument(None, help="论文 id 片段；缺省索引 parsed/analyzed 状态论文"),
    all: bool = typer.Option(False, "--all", help="索引全部可索引内容（含仅摘要论文）"),
    force: bool = typer.Option(False, "--force", help="已在向量库的论文也重建索引"),
) -> None:
    """结构感知分块 → 向量化 → Chroma 增量索引。

    已解析全文的论文按全文分块；无全文但有摘要的论文把摘要作为单块入库
    （不改变生命周期状态，后续下载成功可再升级为全文索引）。
    indexed 严格表示「分析+索引都完成」：parsed（分析失败/未跑）保持原状，
    `pa analyze` 重试仍能扫到。
    """
    cfg = load_config()
    lib = _library(cfg)
    try:
        if ids:
            targets = _resolve(lib, ids)
        elif all:
            targets = lib.list()
        else:
            targets = lib.list(status="parsed") + lib.list(status="analyzed") + lib.list(status="indexed")
        if not targets:
            console.print("没有可索引的论文（需先 parse，或论文带摘要）。")
            return
        store = lifecycle.VectorStore(_data_dir(cfg) / "db")
        ok = skip = 0
        for rec in targets:
            sid, p = rec.paper.source_id, rec.paper
            parsed_path = _parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
            if parsed_path.exists():
                mode = "fulltext"
            elif p.abstract.strip():
                mode = "abstract"
            else:
                console.print(f"{WARN} [dim]{sid}[/dim] {p.title[:36]}…：无全文也无摘要，跳过")
                continue
            result = lifecycle.stage_index(sid, cfg, lib, store=store, mode=mode, force=force)
            if result.status == "skipped":
                skip += 1
                continue
            if result.status == "failed":
                console.print(f"{FAIL} [dim]{sid}[/dim] {p.title[:36]}…：{result.detail}")
                continue  # 单篇失败不中断其余（索引失败已降级/留痕在 lifecycle 落账）
            ok += 1
            console.print(
                f"{OK} [dim]{sid}[/dim] {p.title[:36]}…（{result.chunks} 块，{'全文' if mode == 'fulltext' else '仅摘要'}）"
            )
        extra = f"，{skip} 篇已索引自动跳过（--force 重建）" if skip else ""
        console.print(f"\n索引完成：{ok} 篇入库，向量库共 {store.count()} 块{extra}")
    finally:
        lib.close()
