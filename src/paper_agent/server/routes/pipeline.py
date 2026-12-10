"""长任务：流水线 run / 单篇处理 / 任务查询。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.server import deps, jobs

router = APIRouter()


class RunRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    top_n: int | None = Field(None, ge=1, le=50)
    year_from: int | None = Field(None, ge=1900, le=2100)
    budget: int | None = Field(None, ge=1, le=100)
    max_per_source: int = Field(10, ge=1, le=50)


@router.post("/jobs/run", status_code=202)
def api_run_job(req: RunRequest) -> dict:
    cfg = deps.load_config()
    p = cfg.get("pipeline", {}) or {}
    params = {
        "max_per_source": req.max_per_source,
        "top_n": req.top_n if req.top_n is not None else p.get("top_n", 5),
        "year_from": req.year_from if req.year_from is not None else p.get("year_from"),
        "download_budget": req.budget if req.budget is not None else p.get("download_budget", 10),
    }

    def _run(_result: dict) -> dict:
        state = deps.run_pipeline(req.query, params)
        return {"stats": state["stats"], "notes": state["notes"], "selected": state["selected"]}

    job = jobs.registry_for(cfg).submit("run_pipeline", _run, result={"query": req.query, "params": params})
    return job.to_dict()


@router.post("/papers/{sid}/process", status_code=202)
def api_process_paper(sid: str, lib=Depends(deps.open_lib)) -> dict:
    if lib.get(sid) is None:
        raise HTTPException(404, f"未找到论文：{sid}")

    def _run(result: dict) -> dict:
        cfg = deps.load_config()
        job_lib = paths.library(cfg)  # 任务线程用自己的连接
        try:

            def _progress(stages: list) -> None:
                # jobs.submit 传给任务函数的就是轮询端点返回的同一个 dict：
                # 原地写入阶段快照，前端轮询即时可见（长任务不再跑完才见步骤）
                result["stages"] = [dict(s) for s in stages]

            return deps.process_paper(sid, cfg, job_lib, progress=_progress)
        finally:
            job_lib.close()

    job = jobs.registry_for(deps.load_config()).submit("process_paper", _run, result={"source_id": sid})
    return job.to_dict()


@router.get("/jobs/{job_id}")
def api_job(job_id: str) -> dict:
    job = jobs.registry_for(deps.load_config()).get(job_id)
    if job is None:
        raise HTTPException(404, f"未找到任务：{job_id}")
    return job.to_dict()


@router.delete("/jobs/{job_id}")
def api_delete_job(job_id: str) -> dict:
    """删除一条下载/处理任务记录；进行中的任务拒绝删除。"""
    registry = jobs.registry_for(deps.load_config())
    job = registry.get(job_id)
    if job is None:
        raise HTTPException(404, f"未找到任务：{job_id}")
    if job.status == "running":
        raise HTTPException(409, "任务正在进行中，结束后才能删除")
    registry.delete(job_id)
    return {"ok": True}


@router.get("/jobs")
def api_jobs() -> dict:
    return {"jobs": [j.to_dict() for j in jobs.registry_for(deps.load_config()).list_jobs()]}
