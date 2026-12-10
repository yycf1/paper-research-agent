"""真模型最小冒烟：只在必要的时候验证「模型真的答得出来」。

为什么单独一个脚本：离线自检（scripts/verify_offline.py）能覆盖解析、分块、
检索通路和引用校验，但验证不了「模型拿到证据后能不能给出有用答案」。
那是唯一必须花钱的一步，所以把它隔离出来，默认只演练、不执行。

一次冒烟最多 3 类调用：1 次 query 向量化 + 1 次重排 + 1 次生成
（引用校验失败时允许重问一次，硬上限 4 次）。

用法：
    python scripts/model_smoke.py                      # 演练：只打印将要做什么
    python scripts/model_smoke.py --yes                # 真的跑一次
    python scripts/model_smoke.py --yes --paper "openalex:W3217045679"
    python scripts/model_smoke.py --yes --question "What dataset does this paper use?"

退出码：0 通过；1 失败（含超出调用上限）。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from paper_agent import paths  # noqa: E402
from paper_agent.config import load_config  # noqa: E402
from paper_agent.observability import CallLedger, task_observation  # noqa: E402
from paper_agent.rag.qa import Retriever, answer_question  # noqa: E402
from paper_agent.rag.vectorstore import VectorStore  # noqa: E402

MAX_CALLS = 4
DEFAULT_QUESTION = "What dataset does this paper use?"


def candidate_papers(cfg: dict, limit: int = 8) -> list[tuple[str, str]]:
    ledger = paths.data_dir(cfg) / "library.db"
    if not ledger.is_file():
        return []
    with sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "SELECT source_id, title FROM papers "
            "WHERE status IN ('indexed', 'analyzed') ORDER BY rowid LIMIT ?",
            (limit,),
        ).fetchall()
    return [(sid, title or "") for sid, title in rows]


def pick_target(store: VectorStore, cfg: dict, wanted: str | None) -> tuple[str, str]:
    if wanted:
        if not store.all_hits(paper_id=wanted):
            raise SystemExit(f"{wanted} 没有可检索的索引块：请先处理并索引这篇论文。")
        return wanted, ""
    for sid, title in candidate_papers(cfg):
        if store.all_hits(paper_id=sid):
            return sid, title
    raise SystemExit("本地没有已建立索引的论文，先跑 `pa index`；冒烟不负责建索引。")


def main() -> int:
    parser = argparse.ArgumentParser(description="真模型最小冒烟（默认只演练）")
    parser.add_argument("--paper", help="论文 source_id；默认自动挑一篇已索引的")
    parser.add_argument("--question", default=DEFAULT_QUESTION)
    parser.add_argument("--yes", action="store_true", help="确认执行，会真实消耗额度")
    args = parser.parse_args()

    cfg = load_config()
    store = VectorStore(paths.vector_dir(cfg))
    sid, title = pick_target(store, cfg, args.paper)

    models = {
        "embedding": cfg.get("embedding", {}).get("model"),
        "reranker": cfg.get("reranker", {}).get("model"),
        "chat": cfg.get("llm", {}).get("model"),
    }
    plan = {
        "paper": sid,
        "title": title,
        "question": args.question,
        "models": models,
        "max_calls": MAX_CALLS,
        "estimate": "约 3 次调用：1 次向量化 + 1 次重排 + 1 次生成（引用校验失败会多一次）",
    }

    if not args.yes:
        print("演练模式（未执行）。将执行：")
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        print("\n确认额度可接受后加 --yes 再跑。离线验证请用 scripts/verify_offline.py。")
        return 0

    print(f"冒烟目标：{sid} {title}".strip())
    trace: dict = {}
    ledger = CallLedger()
    try:
        with task_observation(ledger, cfg):
            retriever = Retriever(store, cfg=cfg)
            answer, hits = answer_question(
                args.question, retriever=retriever, k=5, paper_id=sid, trace=trace
            )
    except RuntimeError as exc:
        print(f"冒烟失败：{exc}")
        print("提示：索引与当前嵌入配置不一致时请先 `pa index` 重建。")
        return 1

    summary = ledger.summary()
    result = {
        "answer_status": trace.get("answer_status"),
        "answer": answer,
        "sources": len(hits),
        "citation_check": trace.get("citation_check", {}).get("status"),
        "calls": summary["call_count"],
        "failed_calls": summary["failed_calls"],
        "usage_complete": summary["usage_complete"],
        "prompt_tokens": summary["prompt"],
        "completion_tokens": summary["completion"],
        "embedding_tokens": summary["embedding_tokens"],
        "cost_cny": summary["cost"],
        "cost_note": summary["cost_note"],
        "per_call": [
            {"kind": c["kind"], "model": c["model"], "status": c["status"], "ms": c["elapsed_ms"]}
            for c in summary["calls"]
        ],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))

    ok = True
    if summary["call_count"] > MAX_CALLS:
        print(f"调用次数 {summary['call_count']} 超出上限 {MAX_CALLS}，检查是否发生非预期重试。")
        ok = False
    if result["answer_status"] not in {"generated", "refused"}:
        print(f"答案状态异常：{result['answer_status']}")
        ok = False
    if not result["sources"]:
        print("没有检索到来源。")
        ok = False
    if result["citation_check"] != "passed":
        print(f"引用校验未通过：{result['citation_check']}")
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
