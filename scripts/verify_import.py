"""在独立演示验证目录实测导入/解析/提取/报告/索引，不混入主文献库。"""
import copy
import argparse
import json
from pathlib import Path
from paper_agent.config import load_config
from paper_agent.library import Library
from paper_agent.services.library_ops import import_local_file
from paper_agent.services.process import process_paper
from paper_agent.rag.vectorstore import VectorStore

root = Path(__file__).resolve().parents[1]
cfg = copy.deepcopy(load_config())
parser = argparse.ArgumentParser()
parser.add_argument("--data-dir", default="data/demo-validation")
args = parser.parse_args()
cfg["data_dir"] = args.data_dir
lib = Library(root / cfg["data_dir"] / "library.db")
try:
    rec, new = import_local_file(root / "samples" / "本地测试论文.docx", cfg=cfg, lib=lib, tag="演示验证")
    print("IMPORT", rec.paper.source_id, new, flush=True)
    result = process_paper(rec.paper.source_id, cfg, lib,
        progress=lambda stages: print(stages[-1]["stage"], stages[-1]["status"], flush=True))
    result["vector_chunks"] = VectorStore(root / cfg["data_dir"] / "db").count()
    (root / "docs" / "import_validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    assert result["final_status"] == "indexed" and result["vector_chunks"] > 0
finally:
    lib.close()
