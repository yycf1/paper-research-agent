"""文献生命周期阶段规则：download → parse → experiment → report → index。

状态规则收口（重构）：此前 cli/ingest.py 三命令、graph/pipeline.py 批处理阶段、
services/process.py 单篇驱动各自实现同一套转移规则，min_chars 守卫、产物过期
判定、修复路径以字面量形式漂移（三处阈值、两版修复策略、两份目录命名）。
本模块只编码「单篇规则」，返回 StageResult；「批处理策略」——选谁、怎么报告、
错误粒度、预算/进度——留在各入口（CLI 渲染壳、pipeline 批循环、process 单篇驱动）。

状态语义（与 docs/architecture.md 一致）：
- discovered → downloaded → parsed → analyzed → indexed；每步失败保留原状态并写
  error，重跑从断点继续（download_failed 也重走下载）；
- indexed 严格表示「分析 + 索引都完成」：parsed 论文全文照样入索引（RAG 可检索）
  但状态保持 parsed，`pa analyze` 重试扫描仍能找到；索引失败 indexed 降回 analyzed；
- 仅摘要论文以 abstract 模式入索引，不改状态机，下载成功后可升级全文索引。

产物规则：
- 解析产物 full_text.md 按原文摘要 + 解析契约校验，过期自动降级 downloaded 重解析；
- 知识产物按正文摘要 + 契约校验：experiment 过期降级 parsed 重跑全链；experiment
  未过期而报告缺失/为空（< REPORT_MIN_CHARS 字，M11 前空回复写空报告的历史缺陷
  产物）或过期 → 只补报告，indexed 不降级（降级会让重试扫描看不见）；
- experiment.json 未过期即复用，不重复花这份 token（任何状态、任何入口）。

RuntimeError（缺 API Key 等环境问题）从 analyze 阶段向外传播：CLI 用来中断整批，
pipeline 中断剩余论文，process 捕获后按单篇失败落账。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from paper_agent import paths
from paper_agent.download import download_pdf, safe_dirname
from paper_agent.extraction.experiment_flow import extract_experiment
from paper_agent.extraction.report import EmptyReportError, generate_report
from paper_agent.library import Library
from paper_agent.llm import chat
from paper_agent.parsing import extract_markdown, readable_chars
from paper_agent.rag.embedder import embed
from paper_agent.rag.splitter import chunk_abstract, split_markdown
from paper_agent.rag.vectorstore import VectorStore
from paper_agent.services.versions import (
    EXPERIMENT_CONTRACT,
    REPORT_CONTRACT,
    artifact_current,
    file_digest,
    index_current,
    index_metadata,
    knowledge_current,
    parser_contract,
    save_artifact,
)

# 解析空结果守卫：扫描版 PDF 常见；DOCX 无 OCR 问题，短文档也放行
PARSE_MIN_CHARS_DOCX = 30
PARSE_MIN_CHARS_PDF = 200

# 正常精读报告 600~1000 字；低于此值视为空报告（M11 前缺陷产物）
REPORT_MIN_CHARS = 30

EMPTY_PARSE_DETAIL = "解析结果近乎为空（可能是扫描版 PDF）"
EMPTY_PARSE_GUIDANCE = (
    "可提取文字不足，可能是扫描件或空白文件；请打开原始文件核对，"
    "换用含文本的 PDF/DOCX 后补充全文。当前不支持 OCR。"
)
STALE_PARSE_MSG = "原文或解析契约已变化，重新解析"
STALE_KNOWLEDGE_MSG = "知识版本过期或未登记"


@dataclass
class StageResult:
    """单篇阶段结果；批处理入口据此聚合计数、生成提示、决定是否中断。"""

    status: Literal["ok", "skipped", "failed"]
    detail: str = ""
    tokens: int = 0          # analyze：本次实际消耗（复用 experiment 不计）
    repaired: bool = False   # analyze：experiment 复用、只补报告
    chunks: int = 0          # index：入库块数
    low_confidence: int = 0  # analyze：低置信字段数（CLI 提示用）


# ---------------------------------------------------------------------------
# 阶段 1：下载全文
# ---------------------------------------------------------------------------


def stage_download(sid: str, cfg: dict, lib: Library) -> StageResult:
    """下载单篇全文；失败标记 download_failed（no_link 保持 discovered 可重试）。"""
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    if rec.status not in ("discovered", "download_failed"):
        return StageResult("skipped", "已有原文，跳过")
    if not rec.paper.pdf_urls and rec.paper.source not in {"openalex", "arxiv"} and not rec.paper.doi:
        # 仅摘要且无任何 OA 线索：不算错误，保持 discovered
        return StageResult("failed", "无 OA 全文链接（仅摘要），无法处理")
    try:
        path = download_pdf(rec.paper, paths.papers_dir(cfg), proxy=cfg.get("proxy", "") or "")
    except Exception as exc:
        state = "discovered" if getattr(exc, "code", "") == "no_link" else "download_failed"
        lib.set_status(sid, state, error=str(exc)[:500])
        lib.record_download_attempt(sid, ok=False, code=getattr(exc, "code", None))
        return StageResult("failed", str(exc)[:200])
    lib.set_status(sid, "downloaded", error=None, pdf_path=str(path))
    lib.record_download_attempt(sid, ok=True)
    return StageResult("ok", f"{path.stat().st_size / 1024:.0f} KB")


# ---------------------------------------------------------------------------
# 阶段 2：解析
# ---------------------------------------------------------------------------


def stage_parse(sid: str, cfg: dict, lib: Library) -> StageResult:
    """解析单篇为分节 Markdown；原文/解析契约变化时自动降级 downloaded 重解析。"""
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    parsed_path = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
    if rec.pdf_path and Path(rec.pdf_path).exists() and rec.status != "downloaded":
        if not artifact_current(parsed_path, file_digest(Path(rec.pdf_path)), cfg, parser_contract()):
            lib.set_status(sid, "downloaded", error=STALE_PARSE_MSG)
            rec = lib.get(sid)
    if rec.status != "downloaded":
        return StageResult("skipped", "已解析")
    if not rec.pdf_path or not Path(rec.pdf_path).exists():
        return StageResult("failed", "原文文件缺失")
    pdf_path = Path(rec.pdf_path)
    try:
        # 插图和公式渲染到 full_text.md 同级的 images/，Markdown 里用相对路径引用
        md = extract_markdown(pdf_path, asset_dir=parsed_path.parent / "images")
    except Exception as exc:
        lib.set_status(sid, "downloaded", error=f"解析失败：{exc}"[:500])
        return StageResult("failed", str(exc)[:200])
    if readable_chars(md) < (PARSE_MIN_CHARS_DOCX if str(pdf_path).lower().endswith(".docx") else PARSE_MIN_CHARS_PDF):
        lib.set_status(sid, "downloaded", error=EMPTY_PARSE_GUIDANCE)
        return StageResult("failed", EMPTY_PARSE_DETAIL)
    parsed_path.parent.mkdir(parents=True, exist_ok=True)
    save_artifact(parsed_path, md, file_digest(pdf_path), cfg, parser_contract())
    lib.set_status(sid, "parsed", error=None)
    sections = md.count("\n## ")
    return StageResult("ok", f"{len(md)} 字符" + (f"，{sections} 节" if sections else ""))


# ---------------------------------------------------------------------------
# 阶段 3+4：知识提取（experiment + report）
# ---------------------------------------------------------------------------


def analysis_state(sid: str, cfg: dict, lib: Library) -> tuple[bool, bool]:
    """(experiment.json 是否未过期, 报告是否完好)；供编排入口做跳过/修复决策。"""
    md_path = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
    if not md_path.exists():
        return False, False
    markdown = md_path.read_text(encoding="utf-8")
    out_dir = paths.knowledge_dir(cfg) / safe_dirname(sid)
    rp = out_dir / "report.md"
    rep_ok = False
    if rp.exists():
        try:
            rep_ok = (len(rp.read_text(encoding="utf-8").strip()) >= REPORT_MIN_CHARS
                      and artifact_current(rp, markdown, cfg, REPORT_CONTRACT))
        except OSError:
            rep_ok = False
    return (artifact_current(out_dir / "experiment.json", markdown, cfg, EXPERIMENT_CONTRACT), rep_ok)


def _confidence_count(experiment: dict) -> int:
    return sum(1 for v in (experiment.get("confidence") or {}).values() if v == "low")


def stage_experiment(sid: str, cfg: dict, lib: Library, *, chat_fn: Callable = chat) -> StageResult:
    """提取实验结构并落盘；experiment.json 未过期即复用（不重复付费）。

    analyzed/indexed 且 experiment 过期时先降级 parsed（重试扫描可见）。
    RuntimeError（缺 Key 等环境问题）向外传播，由入口决定中断策略。
    """
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    if rec.status not in ("parsed", "analyzed", "indexed"):
        return StageResult("failed", "论文尚未解析")
    md_path = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
    if not md_path.exists():
        return StageResult("failed", "缺少解析文本")
    markdown = md_path.read_text(encoding="utf-8")
    out_dir = paths.knowledge_dir(cfg) / safe_dirname(sid)
    exp_path = out_dir / "experiment.json"
    if rec.status in ("analyzed", "indexed") and not artifact_current(exp_path, markdown, cfg, EXPERIMENT_CONTRACT):
        lib.set_status(sid, "parsed", error=STALE_KNOWLEDGE_MSG)
    if artifact_current(exp_path, markdown, cfg, EXPERIMENT_CONTRACT):
        try:
            loaded = json.loads(exp_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            loaded = None
        if isinstance(loaded, dict):
            # 产物未过期即复用（不重复花这份 token）；token_usage 缺失只影响成本账显示
            return StageResult("skipped", "复用上次提取结果（未过期）",
                               low_confidence=_confidence_count(loaded))
    try:
        experiment = extract_experiment(markdown, chat_fn=chat_fn)
    except RuntimeError:
        raise
    except Exception as exc:
        lib.set_status(sid, "parsed", error=f"分析失败：{exc}"[:500])
        return StageResult("failed", str(exc)[:200])
    out_dir.mkdir(parents=True, exist_ok=True)
    save_artifact(exp_path, json.dumps(experiment, ensure_ascii=False, indent=2),
                  markdown, cfg, EXPERIMENT_CONTRACT)
    usage = experiment.get("token_usage") or {}
    return StageResult("ok", "experiment.json",
                       tokens=int(usage.get("prompt", 0)) + int(usage.get("completion", 0)),
                       low_confidence=_confidence_count(experiment))


def stage_report(sid: str, cfg: dict, lib: Library, *, chat_fn: Callable = chat) -> StageResult:
    """生成精读报告并推进状态：parsed → analyzed；修复路径保留原状态（indexed 不降级）。

    报告失败统一降回 parsed 并写 error（修复路径上的 indexed 也降级——报告残缺
    的 indexed 是不完整状态，必须让重试扫描看得见）。
    """
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    md_path = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
    if not md_path.exists():
        return StageResult("failed", "缺少解析文本")
    markdown = md_path.read_text(encoding="utf-8")
    try:
        report, report_usage = generate_report(markdown, chat_fn=chat_fn)
    except EmptyReportError as exc:  # RuntimeError 子类，须先于 RuntimeError 捕获
        lib.set_status(sid, "parsed", error=f"分析失败：{exc}"[:500])
        return StageResult("failed", str(exc)[:200])
    except RuntimeError:
        raise
    except Exception as exc:
        lib.set_status(sid, "parsed", error=f"分析失败：{exc}"[:500])
        return StageResult("failed", str(exc)[:200])
    out_dir = paths.knowledge_dir(cfg) / safe_dirname(sid)
    save_artifact(out_dir / "report.md", report, markdown, cfg, REPORT_CONTRACT)
    cur = lib.get(sid).status
    lib.set_status(sid, cur if cur in ("analyzed", "indexed") else "analyzed", error=None)
    return StageResult("ok", "report.md",
                       tokens=int(report_usage.get("prompt", 0)) + int(report_usage.get("completion", 0)))


def stage_analyze(sid: str, cfg: dict, lib: Library, *, chat_fn: Callable = chat) -> StageResult:
    """知识提取组合阶段：experiment → report，编码全部修复/复用规则。

    analyzed/indexed 且两份产物都完好 → skipped；experiment 未过期只补报告
    （repaired=True）；experiment 过期降级 parsed 重跑全链。
    """
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    if rec.status not in ("parsed", "analyzed", "indexed"):
        return StageResult("failed", "论文尚未解析")
    if rec.status in ("analyzed", "indexed"):
        exp_cur, rep_ok = analysis_state(sid, cfg, lib)
        if exp_cur and rep_ok:
            return StageResult("skipped", "已分析")
    exp_res = stage_experiment(sid, cfg, lib, chat_fn=chat_fn)
    if exp_res.status == "failed":
        return exp_res
    rep_res = stage_report(sid, cfg, lib, chat_fn=chat_fn)
    if rep_res.status == "failed":
        return rep_res
    return StageResult("ok", "experiment.json + report.md",
                       tokens=exp_res.tokens + rep_res.tokens,
                       repaired=exp_res.status == "skipped",
                       low_confidence=exp_res.low_confidence)


# ---------------------------------------------------------------------------
# 阶段 5：向量索引
# ---------------------------------------------------------------------------


def _index_failure(lib: Library, rec, detail: str, *, lib_error: str | None = None) -> StageResult:
    """索引失败的统一落账：indexed 降回 analyzed，其余状态保留并写 error。"""
    lib.set_status(rec.paper.source_id,
                   "analyzed" if rec.status == "indexed" else rec.status,
                   error=(lib_error or f"索引失败：{detail}")[:500])
    return StageResult("failed", detail)


def _index_promote(lib: Library, rec, mode: str) -> None:
    """仅对 analyzed 的全文索引推进到 indexed（parsed 保持原状可被 analyze 重试）。"""
    if mode == "fulltext" and rec.status == "analyzed":
        lib.set_status(rec.paper.source_id, "indexed", error=None)


def stage_index(sid: str, cfg: dict, lib: Library, store: VectorStore | None = None, *,
                mode: Literal["fulltext", "abstract"] = "fulltext",
                force: bool = False) -> StageResult:
    """分块 → 向量化 → 入向量库；index_current 命中且未 force 则跳过。

    store 可由批处理入口传入复用（避免逐篇重建 Chroma client）；
    abstract 模式只入库不改状态机；fulltext 模式承担 analyzed → indexed 推进。
    """
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    store = store if store is not None else VectorStore(paths.vector_dir(cfg))
    if mode == "abstract":
        markdown = rec.paper.abstract
        if not markdown.strip():
            return StageResult("failed", "无摘要可索引")
        chunks = chunk_abstract(sid, rec.paper.title, markdown)
    else:
        md_path = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
        if not md_path.exists():
            return _index_failure(lib, rec, "解析文本缺失，不能声明索引就绪")
        markdown = md_path.read_text(encoding="utf-8")
        if rec.status in ("analyzed", "indexed") and not knowledge_current(
                paths.knowledge_dir(cfg) / safe_dirname(sid), markdown, cfg):
            lib.set_status(sid, "parsed", error="知识产物过期或版本未登记，索引不代表分析已完成")
            rec = lib.get(sid)
        chunks = split_markdown(markdown, sid, rec.paper.title)
    if not chunks:
        return _index_failure(lib, rec, "分块结果为空", lib_error="分块为空，索引不可用")
    metas = index_metadata(markdown, chunks, cfg, mode)
    if index_current(store, sid, metas) and not force:
        _index_promote(lib, rec, mode)
        return StageResult("skipped", "索引内容与配置版本一致")
    try:
        vectors = embed([c.text for c in chunks], cfg=cfg)
        store.upsert_paper_chunks(sid, [c.text for c in chunks], metas, vectors)
    except Exception as exc:
        return _index_failure(lib, rec, str(exc)[:200])
    _index_promote(lib, rec, mode)
    return StageResult("ok", f"{len(chunks)} 块", chunks=len(chunks))
