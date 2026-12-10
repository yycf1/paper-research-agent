"""从已有解析文本重建演示论文索引，不重复下载和 LLM 分析。"""
import argparse
from pathlib import Path
from paper_agent import paths
from paper_agent.config import load_config
from paper_agent.download import safe_dirname
from paper_agent.rag.embedder import embed
from paper_agent.rag.splitter import split_markdown
from paper_agent.rag.vectorstore import VectorStore

parser = argparse.ArgumentParser()
parser.add_argument("--paper-id", action="append", default=[])
parser.add_argument("--store-path", type=Path)
args = parser.parse_args()
cfg = load_config()
lib = paths.library(cfg)
store = VectorStore(args.store_path or paths.vector_dir(cfg))
try:
    records = [r for r in lib.list() if r.status in ("analyzed", "indexed")]
    if args.paper_id:
        records = [r for r in records if r.paper.source_id in args.paper_id]
    for record in records:
        sid = record.paper.source_id
        md = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
        if not md.exists():
            continue
        chunks = split_markdown(md.read_text(encoding="utf-8"), sid, record.paper.title)
        if not chunks:
            continue
        vectors = embed([c.text for c in chunks], cfg=cfg)
        n = store.upsert_paper_chunks(sid, [c.text for c in chunks],
            [{**c.metadata, "mode": "fulltext"} for c in chunks], vectors)
        lib.set_status(sid, "indexed", error=None)
        print(f"{sid}: {n} chunks", flush=True)
finally:
    lib.close()
