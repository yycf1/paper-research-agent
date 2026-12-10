"""复现产物：方案生成、工作区文件浏览。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query

from paper_agent import paths
from paper_agent.download import safe_dirname
from paper_agent.server import deps

router = APIRouter()

_REPRO_VIEW_EXTS = (".py", ".md", ".txt", ".json", ".log")
_REPRO_FILE_MAX_BYTES = 200_000  # 文件查看上限：工作区是代码/日志，超限截断


def _repro_base(cfg: dict, sid: str) -> Path:
    return paths.data_dir(cfg) / "repro" / safe_dirname(sid)


@router.post("/papers/{sid}/plan")
def api_plan_paper(sid: str, lib=Depends(deps.open_lib)) -> dict:
    """生成复现方案（repro_plan.md）：须已分析；同步调用，LLM 通常 10~40s。"""
    sid = deps.resolve_sid(sid, lib)
    cfg = deps.load_config()
    try:
        plan, usage = deps.generate_repro_plan(sid, cfg=cfg, lib=lib)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:  # 空回复 / 缺 Key
        raise HTTPException(503, str(exc)) from exc
    return {
        "source_id": sid,
        "repro_plan": plan,
        "tokens": usage.get("prompt", 0) + usage.get("completion", 0),
    }


@router.get("/papers/{sid}/repro")
def api_paper_repro(sid: str, lib=Depends(deps.open_lib)) -> dict:
    """复现产物概览：方案 + 工作区文件列表 + 运行记录（M24 浏览器可见化）。"""
    sid = deps.resolve_sid(sid, lib)
    cfg = deps.load_config()
    base = _repro_base(cfg, sid)
    ws = base / "workspace"
    files: list[dict] = []
    if ws.is_dir():
        for p in ws.iterdir():
            if p.is_file():
                st = p.stat()
                files.append({"name": p.name, "bytes": st.st_size, "mtime": st.st_mtime})
        files.sort(key=lambda x: x["mtime"], reverse=True)
    runs: list[dict] = []
    runs_path = base / "runs.jsonl"
    if runs_path.exists():
        for line in runs_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                runs.append(json.loads(line))
            except ValueError:
                continue
        runs.reverse()  # 新→旧
    plan_path = paths.knowledge_dir(cfg) / safe_dirname(sid) / "repro_plan.md"
    plan = plan_path.read_text(encoding="utf-8") if plan_path.exists() else None
    return {"source_id": sid, "plan": plan, "files": files, "runs": runs}


@router.get("/papers/{sid}/repro/file")
def api_paper_repro_file(sid: str, name: str = Query(""), lib=Depends(deps.open_lib)) -> dict:
    """查看工作区文件内容：白名单与执行器同一套（纯文件名 + 扩展名限制）。"""
    sid = deps.resolve_sid(sid, lib)
    name = str(name or "").strip()
    if not name or Path(name).name != name:
        raise HTTPException(400, "文件名非法（只允许纯文件名）")
    if not name.endswith(_REPRO_VIEW_EXTS):
        raise HTTPException(400, "只允许查看 .py/.md/.txt/.json/.log 文件")
    path = _repro_base(deps.load_config(), sid) / "workspace" / name
    if not path.is_file():
        raise HTTPException(404, f"文件不存在：{name}")
    data = path.read_bytes()[:_REPRO_FILE_MAX_BYTES]
    return {"name": name, "content": data.decode("utf-8", errors="replace")}
