"""离线全链路自检：不联网、不调用任何真实模型。

覆盖本项目改动最频繁的三段——解析、分块、检索问答：
  1. 解析：段落结构、插图落盘、公式/图内文字不污染正文、参考文献不误吞正文
  2. 分块：图片行已剔除、块内容非空、章节/页码元信息完整
  3. 检索问答：确定性哈希向量 + 词重叠重排 + 脚本化回答，验证召回通路与引用校验

它验证的是「结构与契约」，不是「答案质量」。答案质量必须用真实模型，
那条路径见 scripts/model_smoke.py（有调用次数上限）。

用法：
    python scripts/verify_offline.py                 # 检查本地前 3 篇 PDF
    python scripts/verify_offline.py --papers 5      # 多查几篇
    python scripts/verify_offline.py --keep          # 保留临时产物便于排查
    python scripts/verify_offline.py --json report.json

退出码：0 全部通过；1 有失败项。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from paper_agent import paths  # noqa: E402
from paper_agent.download import safe_dirname  # noqa: E402
from paper_agent.parsing import extract_markdown, readable_chars  # noqa: E402
from paper_agent.rag.qa import Retriever, answer_question  # noqa: E402
from paper_agent.rag.splitter import split_markdown  # noqa: E402
from paper_agent.rag.vectorstore import VectorStore  # noqa: E402
from paper_agent.services.versions import index_metadata  # noqa: E402

VECTOR_DIM = 96
EMBED_MODEL = "offline-hash-96"


# ---------------------------------------------------------------- 假模型实现


def hash_vector(text: str, dim: int = VECTOR_DIM) -> list[float]:
    """字符 bigram 哈希成向量，L2 归一化。

    确定性、无依赖。它没有语义能力，但足以让向量库真正跑一遍写入/查询路径，
    检查的是「通路」而不是「语义质量」。
    """
    vec = [0.0] * dim
    for i in range(max(1, len(text) - 1)):
        gram = text[i : i + 2]
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=4).hexdigest()
        vec[int(digest, 16) % dim] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class FakeEmbedder:
    """记录调用次数，便于断言「没有意外多算」。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [hash_vector(t) for t in texts]


def fake_rerank(query: str, hits, config=None, *, k: int):
    """按词级重叠打分；签名与 rag.reranker.rerank 一致。

    分数上限 0.95、不相关时 0.05——低于默认拒答阈值 0.1。
    这样「相关能答、不相关拒答」两条分支都能在离线下被验证，
    而不是永远给出一个恒定的高分。
    """
    q_tokens = _tokens(query)
    ranked = []
    for hit in hits:
        overlap = len(q_tokens & _tokens(hit.text)) / (len(q_tokens) or 1)
        ranked.append(replace(hit, relevance_score=round(0.05 + 0.90 * min(1.0, overlap), 4)))
    ranked.sort(key=lambda h: -h.relevance_score)
    return ranked[:k]


def _tokens(text: str) -> set[str]:
    """英文取词干级词，中文取 bigram；用于离线替身的相关性打分。"""
    import re

    words = {w for w in re.findall(r"[a-z]{3,}", text.lower())}
    if words:
        return words
    return {text[i : i + 2] for i in range(max(0, len(text) - 1)) if text[i : i + 2].strip()}


class ScriptedChat:
    """按预设返回答案并记录输入，用于验证引用校验而不是模型能力。"""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[list[dict]] = []

    def __call__(self, messages, **kwargs):
        self.calls.append(messages)
        return self.reply, {"prompt": 1, "completion": 1, "model": "scripted"}


# ---------------------------------------------------------------- 检查框架


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.failures: list[str] = []

    def ok(self, name: str, detail: str = "") -> None:
        self.checks.append({"check": name, "status": "ok", "detail": detail})

    def fail(self, name: str, detail: str) -> None:
        self.checks.append({"check": name, "status": "failed", "detail": detail})
        self.failures.append(f"{name}: {detail}")

    def expect(self, name: str, condition: bool, detail: str) -> bool:
        (self.ok if condition else self.fail)(name, detail)
        return condition


def paragraphs(markdown: str) -> list[str]:
    return [p for p in markdown.split("\n\n") if p.strip() and not p.lstrip().startswith("<!--")]


def expected_figures(pdf_path: Path) -> bool:
    """这一篇是否存在「应该被导出」的插图（大位图或成块矢量图）。"""
    try:
        import pymupdf
    except ImportError:  # pragma: no cover - 解析依赖缺失时跳过该判定
        return False
    with pymupdf.open(pdf_path) as doc:
        for page in doc:
            for block in page.get_text("dict").get("blocks", []):
                if block.get("type") == 1:
                    rect = block["bbox"]
                    if rect[2] - rect[0] >= 48 and rect[3] - rect[1] >= 48:
                        return True
            for drawing in page.get_drawings():
                rect = drawing["rect"]
                if rect.width > 120 and rect.height > 80:
                    return True
    return False


# ---------------------------------------------------------------- 1. 解析层


def check_parsing(report: Report, pdfs: list[Path], workdir: Path) -> list[tuple[str, str]]:
    """返回 [(source_id, markdown)] 供后续分块与检索复用。"""
    samples: list[tuple[str, str]] = []
    figure_expected = 0
    figure_rendered = 0

    for pdf in pdfs:
        sid = f"offline:{pdf.parent.name}"
        asset_dir = workdir / "assets" / pdf.parent.name
        markdown = extract_markdown(pdf, asset_dir=asset_dir)
        samples.append((sid, markdown))

        body = readable_chars(markdown)
        paras = paragraphs(markdown)
        report.expect(f"{sid}.正文非空", body > 3000, f"{body} 字符")
        report.expect(f"{sid}.段落结构", len(paras) >= 8, f"{len(paras)} 段")

        # 每页都应有内容：全零页意味着版面排序把整页丢了
        page_marks = markdown.count("<!-- p.")
        empty_pages = _empty_pages(markdown)
        report.expect(
            f"{sid}.无空页",
            not empty_pages,
            f"{page_marks} 页，空页 {empty_pages[:5]}" if empty_pages else f"{page_marks} 页",
        )

        # 参考文献剥离：只允许在文末发生，且不能吞掉大半正文
        if "参考文献已剥离" in markdown:
            head = markdown.split("参考文献已剥离", 1)[0]
            kept_ratio = len(head) / max(1, len(markdown))
            report.expect(
                f"{sid}.参考文献剥离位置",
                kept_ratio >= 0.5,
                f"剥离后保留 {kept_ratio:.0%} 字符（应 ≥50%，更低说明吞了正文）",
            )

        # 插图：PDF 里明显有图却没导出，就是解析器退化的信号
        if expected_figures(pdf):
            figure_expected += 1
            pngs = sorted(asset_dir.glob("*.png")) if asset_dir.is_dir() else []
            refs = markdown.count("![")
            figure_rendered += 1 if pngs else 0
            report.expect(
                f"{sid}.插图导出",
                bool(pngs) and refs > 0,
                f"PNG {len(pngs)} 个 / Markdown 引用 {refs} 处",
            )
        else:
            report.ok(f"{sid}.插图导出", "该 PDF 无大图区域，跳过")

        # 图内文字不能以图注形式出现在正文（会污染阅读和索引）
        report.expect(
            f"{sid}.图注干净",
            "图内文字" not in markdown,
            "未残留图内文字注释" if "图内文字" not in markdown else "仍残留图内文字注释",
        )

    if figure_expected:
        report.ok("插图总体", f"{figure_rendered}/{figure_expected} 篇应出图者实际出图")
    return samples


def _empty_pages(markdown: str) -> list[int]:
    """统计每页正文字符数，返回 <80 字符的页码。"""
    counts: dict[int, int] = {}
    current: int | None = None
    for line in markdown.split("\n"):
        stripped = line.strip()
        if stripped.startswith("<!-- p.") and stripped.endswith("-->"):
            current = int(stripped[7:-3])
            counts.setdefault(current, 0)
            continue
        if current is not None and not stripped.startswith("<!--"):
            counts[current] += len(stripped)
    return [page for page, chars in sorted(counts.items()) if chars < 80]


# ---------------------------------------------------------------- 2. 分块层


def check_chunking(report: Report, samples: list[tuple[str, str]], cfg: dict) -> list[tuple[str, str, list]]:
    indexed: list[tuple[str, str, list]] = []
    for sid, markdown in samples:
        title = f"离线样本 {sid}"
        # 按真实路径落盘：检索侧会读 parsed/{sid}/full_text.md 校验索引指纹，
        # 跳过这一步就会触发「索引与解析文本不一致」——那说明校验本身是有效的。
        parsed = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
        parsed.parent.mkdir(parents=True, exist_ok=True)
        parsed.write_text(markdown, encoding="utf-8")

        chunks = split_markdown(markdown, sid, title)
        if not chunks:
            report.fail(f"{sid}.分块", "未产出任何块")
            continue
        indexed.append((sid, markdown, chunks))

        with_image = [c for c in chunks if "![" in c.text]
        report.expect(f"{sid}.图片行不入索引", not with_image, f"{len(with_image)} 个块含图片标记")

        empty = [c for c in chunks if not c.text.strip()]
        report.expect(f"{sid}.块非空", not empty, f"{len(empty)} 个空块")

        missing_meta = [
            c for c in chunks if not c.metadata.get("section") or c.metadata.get("page") is None
        ]
        report.expect(f"{sid}.块元信息", not missing_meta, f"{len(missing_meta)} 个块缺 section/page")

        report.ok(f"{sid}.分块", f"{len(chunks)} 块，平均 {sum(len(c.text) for c in chunks)//len(chunks)} 字符")
    return indexed


# ---------------------------------------------------------------- 3. 检索问答层


def check_retrieval(report: Report, indexed: list[tuple[str, str, list]], cfg: dict) -> None:
    if not indexed:
        report.fail("检索问答", "没有可分块样本，跳过")
        return

    store = VectorStore(paths.vector_dir(cfg))
    embedder = FakeEmbedder()
    ids: list[str] = []
    for sid, markdown, chunks in indexed:
        store.upsert_paper_chunks(
            sid,
            [c.text for c in chunks],
            index_metadata(markdown, chunks, cfg, "fulltext"),
            [hash_vector(c.text) for c in chunks],
        )
        ids.append(sid)

    total = sum(len(chunks) for _, _, chunks in indexed)
    report.expect("向量库写入", store.count() == total, f"库内 {store.count()} / 预期 {total}")

    retriever = Retriever(store, embed_fn=embedder, cfg=cfg, rerank_fn=fake_rerank)

    # 用样本正文里的真实词作查询，保证 BM25 有命中；dense 侧只验证通路
    first_sid, first_md, _ = indexed[0]
    query = _pick_query(first_md)
    trace: dict = {}
    hits = retriever.retrieve(query, k=5, paper_id=first_sid, trace=trace)
    report.expect("检索召回", bool(hits), f"query={query!r} 命中 {len(hits)} 条")
    if hits:
        report.expect(
            "检索作用域",
            all(h.paper_id == first_sid for h in hits),
            f"越界 {[h.paper_id for h in hits if h.paper_id != first_sid]}",
        )
        scores = [h.relevance_score or 0 for h in hits]
        report.expect("重排单调", scores == sorted(scores, reverse=True), str([round(s, 3) for s in scores]))
        report.expect(
            "重排高于阈值",
            max(scores) >= 0.1,
            f"最高分 {max(scores):.3f}（阈值 0.1）",
        )
        # 候选 20 条、最终只留 k 条：截断发生在重排之后，不能把候选全塞给模型
        report.expect("最终条数受限", len(hits) == 5, f"返回 {len(hits)} 条（k=5）")
    report.expect(
        "检索分阶段记录",
        trace.get("stage_status", {}).get("fused") == "ok",
        str(trace.get("stage_status", {})),
    )
    report.expect(
        "假向量已生效",
        embedder.calls >= 1,
        f"假向量化被调用 {embedder.calls} 次（真实模型 0 次）",
    )

    # 问答编排：脚本化回答必须通过引用校验，且来源可追溯
    chat = ScriptedChat("合成数据集使用固定划分 [1]。")
    answer_trace: dict = {}
    answer, used = answer_question(
        query, retriever=retriever, k=5, paper_id=first_sid, chat_fn=chat, trace=answer_trace
    )
    report.expect("答案生成", answer_trace.get("answer_status") == "generated", str(answer_trace.get("answer_status")))
    report.expect("引用校验", answer_trace.get("citation_check", {}).get("status") == "passed",
                  str(answer_trace.get("citation_check")))
    report.expect("来源可追溯", bool(used) and all(h.chunk_id for h in used), f"{len(used)} 条来源")
    report.expect("脚本模型调用次数", len(chat.calls) == 1, f"{len(chat.calls)} 次（引用校验通过时不应重问）")
    report.ok("问答样例", answer[:40])

    # 越界查询必须被拒，而不是拿别的论文回答
    empty = retriever.retrieve(query, k=5, paper_id="offline:不存在", trace={})
    report.expect("未知范围不串库", not empty, f"命中 {len(empty)} 条")

    # 完全不相关的查询必须走拒答分支，否则等于在验证一条「胡说也会答」的通路
    noise_chat = ScriptedChat("不该出现 [1]。")
    noise_trace: dict = {}
    answer_question(
        "zzzq unrelated quasarterm", retriever=retriever, k=5,
        paper_id=first_sid, chat_fn=noise_chat, trace=noise_trace,
    )
    status = noise_trace.get("answer_status")
    report.expect(
        "不相关查询拒答",
        status in {"low_evidence", "no_hits"},
        f"answer_status={status}",
    )
    report.expect("拒答不走模型", not noise_chat.calls, f"模型被调用 {len(noise_chat.calls)} 次")


def _pick_query(markdown: str) -> str:
    """挑一个正文里的实词作关键词查询。

    不能用出现频率最高的词——期刊页眉的 "journal"、"volume" 会排第一，
    它几乎不出现在正文块里，BM25 和向量都召不回东西，白白制造假失败。
    """
    import re
    from collections import Counter

    noise = {
        "journal", "volume", "issue", "https", "elsevier", "rights", "reserved",
        "abstract", "keywords", "article", "published", "copyright", "license",
    }
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z\-]{5,}", markdown)]
    for word, _count in Counter(w for w in words if w not in noise).most_common(5):
        return word
    for line in paragraphs(markdown):
        if len(line) > 12:
            return line[:12]
    return "method"


# ---------------------------------------------------------------- 入口


def main() -> int:
    parser = argparse.ArgumentParser(description="离线全链路自检（零真实模型调用）")
    parser.add_argument("--papers", type=int, default=3, help="检查前 N 篇本地 PDF")
    parser.add_argument("--keep", action="store_true", help="保留临时目录")
    parser.add_argument("--json", type=Path, help="把报告写成 JSON")
    args = parser.parse_args()

    pdfs = sorted((ROOT / "data" / "papers").glob("*/paper.pdf"))[: max(1, args.papers)]
    if not pdfs:
        print("未找到 data/papers/*/paper.pdf，无法做解析自检。")
        return 1

    workdir = Path(tempfile.mkdtemp(prefix="pa-offline-"))
    cfg = {
        "data_dir": str(workdir / "data"),
        "embedding": {"model": EMBED_MODEL},
        "retrieval": {"mode": "hybrid", "hybrid": True, "candidate_k": 20, "min_rerank_score": 0.1},
        "reranker": {"enabled": True},
        "notes": {"in_retrieval": False},
    }
    report = Report()
    try:
        samples = check_parsing(report, pdfs, workdir)
        indexed = check_chunking(report, samples, cfg)
        check_retrieval(report, indexed, cfg)
    finally:
        if args.keep:
            print(f"临时目录保留在：{workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)

    payload = {
        "real_model_calls": 0,
        "papers_checked": [p.parent.name for p in pdfs],
        "checks": report.checks,
        "failures": report.failures,
    }
    if args.json:
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    for item in report.checks:
        mark = "OK  " if item["status"] == "ok" else "FAIL"
        print(f"[{mark}] {item['check']}: {item['detail']}")
    print()
    print(f"共 {len(report.checks)} 项，失败 {len(report.failures)} 项，真实模型调用 0 次")
    if report.failures:
        for failure in report.failures:
            print("  -", failure)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
