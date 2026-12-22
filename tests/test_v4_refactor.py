"""v4 重构全栈后端核心测试：
- 双平台模型与防过期中心（llm 与 embedding 独立解耦、快捷切模型、过期错误分类）
- PDF 表格 Markdown 化、layout.json 与精确 bbox 定位
- 统一研究课题（含旧库 groups/tag 迁移）、三色页边卡片、跨篇对比表、成稿组装与 Word(.docx) 导出
- 统一流式 Function-Calling Agent（通用直答不报证据不足、论文工具调用带引用、模型过期实时拦截）
- 内置示例课题种子与多源拓荒流
"""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient

from paper_agent import llm
from paper_agent.config import load_config, resolve_endpoint
from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.parsing import extract_markdown_with_layout, locate_quote_in_pdf
from paper_agent.projects import ProjectStore
from paper_agent.rag.splitter import split_markdown
from paper_agent.server import deps
from paper_agent.server.app import create_app


def _make_client(monkeypatch, tmp_path: Path) -> tuple[TestClient, dict]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg: dict = {
        "data_dir": str(data_dir),
        "proxy": "",
        "sources": {"openalex": {"enabled": True}, "arxiv": {"enabled": True}, "europepmc": {"enabled": True}},
        "llm": {
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "glm5.3flash",
            "runtime_api_key": "sk-chat-key-1234",
            "models": [
                {"id": "glm5.3flash", "label": "GLM 5.3 Flash", "thinking": "auto"},
                {"id": "qwen-plus", "label": "Qwen Plus", "thinking": "off"},
            ],
        },
        "embedding": {
            "base_url": "https://api.siliconflow.cn/v1",
            "model": "BAAI/bge-m3",
            "runtime_api_key": "sk-emb-key-9876",
        },
        "reranker": {
            "enabled": True,
            "base_url": "https://api.siliconflow.cn/v1",
            "model": "BAAI/bge-reranker-v2-m3",
            "runtime_api_key": "sk-emb-key-9876",
        },
    }

    def _load():
        # 动态叠加 settings.json（模拟真实 load_config 行为但隔离在 tmp_path）
        sp = data_dir / "settings.json"
        out = json.loads(json.dumps(cfg))
        if sp.is_file():
            rt = json.loads(sp.read_text(encoding="utf-8"))
            if rt.get("base_url"):
                out["llm"]["base_url"] = rt["base_url"]
            if rt.get("model"):
                out["llm"]["model"] = rt["model"]
            if rt.get("api_key"):
                out["llm"]["runtime_api_key"] = rt["api_key"]
            if isinstance(rt.get("llm_models"), list):
                out["llm"]["models"] = rt["llm_models"]
            if isinstance(rt.get("embedding"), dict):
                for k in ("base_url", "model"):
                    if rt["embedding"].get(k):
                        out["embedding"][k] = rt["embedding"][k]
                if rt["embedding"].get("api_key"):
                    out["embedding"]["runtime_api_key"] = rt["embedding"]["api_key"]
            if isinstance(rt.get("reranker"), dict):
                if "enabled" in rt["reranker"]:
                    out["reranker"]["enabled"] = rt["reranker"]["enabled"]
            if isinstance(rt.get("sources"), dict):
                for sname, sval in rt["sources"].items():
                    if isinstance(sval, bool):
                        out.setdefault("sources", {}).setdefault(sname, {})["enabled"] = sval
            if isinstance(rt.get("source_keys"), dict):
                for sname, sval in rt["source_keys"].items():
                    if isinstance(sval, str) and sval.strip():
                        out.setdefault("sources", {}).setdefault(sname, {})["api_key"] = sval.strip()
            if rt.get("theme"):
                out["theme"] = rt["theme"]
        return out

    monkeypatch.setattr(deps, "load_config", _load)
    monkeypatch.setattr("paper_agent.config.settings_path", lambda _c: data_dir / "settings.json")
    monkeypatch.setattr("paper_agent.server.routes.settings.settings_path", lambda _c: data_dir / "settings.json")
    return TestClient(create_app(require_auth=False)), cfg


def test_dual_platform_settings_decoupled(monkeypatch, tmp_path: Path):
    client, _ = _make_client(monkeypatch, tmp_path)

    # 修改对话端点 Key，不应覆盖硅基流动 Embedding Key
    r = client.put("/api/settings", json={
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-max",
        "api_key": "sk-new-chat-9999",
        "embedding": {
            "base_url": "https://api.siliconflow.cn/v1",
            "model": "BAAI/bge-m3",
            "api_key": "sk-siliconflow-5555",
        },
        "reranker": {"enabled": False},
    })
    assert r.status_code == 200
    body = r.json()
    assert body["llm"]["model"] == "qwen-max"
    assert body["llm"]["api_key_masked"].endswith("9999")
    assert body["embedding"]["api_key_masked"].endswith("5555")
    assert body["reranker"]["enabled"] is False

    # 再次只更新对话模型与 Key（不传 embedding），硅基流动 Key 保持不变
    r2 = client.put("/api/settings", json={"model": "glm5.3flash", "api_key": "sk-chat-2222"})
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["llm"]["api_key_masked"].endswith("2222")
    assert b2["embedding"]["api_key_masked"].endswith("5555")

    # 顶部快捷切模型
    r3 = client.patch("/api/settings/active-model", json={"model": "qwen-plus", "thinking": "off"})
    assert r3.status_code == 200
    assert r3.json()["model"] == "qwen-plus"
    assert any(m["id"] == "qwen-plus" for m in r3.json()["models"])


def test_classify_expired_model_error():
    err = llm.classify_llm_error(RuntimeError("Error code: 404 - model_not_found: glm5.3flash does not exist"), "glm5.3flash")
    assert err.code == "model_expired"
    assert "glm5.3flash" in err.user_message

    err_q = llm.classify_llm_error(RuntimeError("insufficient_quota: 余额不足"), "qwen-max")
    assert err_q.code == "insufficient_quota"


def test_pdf_layout_bbox_and_atomic_table_split():
    demo_pdf = Path("web/public/research-demo/cross-validation.pdf")
    md, layout = extract_markdown_with_layout(demo_pdf)
    assert layout["total_pages"] >= 1
    assert len(layout["blocks"]) > 0
    first_text = layout["blocks"][0]["text"]
    loc = locate_quote_in_pdf(demo_pdf, first_text[:45], page=1)
    assert loc is not None
    assert loc["page"] == 1
    assert len(loc["rects"]) >= 1
    assert 0 <= loc["rects"][0]["x0"] < loc["rects"][0]["x1"] <= 1

    # 表格原子分块测试
    md_with_table = (
        "<!-- p.4 -->\n## 4 Experiments\n\nIntro paragraph.\n\n"
        "<!-- table:p4-t1 -->\n| Model | Acc | F1 |\n| --- | --- | --- |\n| Ours | 94.2 | 93.8 |\n| Base | 89.1 | 88.5 |\n<!-- /table -->\n"
    )
    chunks = split_markdown(md_with_table, "p1", "Test Paper")
    table_chunks = [c for c in chunks if c.kind == "table"]
    assert len(table_chunks) == 1
    assert "| Ours | 94.2 | 93.8 |" in table_chunks[0].text
    assert table_chunks[0].page == 4


def test_projects_migration_cards_drafts_and_docx_export(monkeypatch, tmp_path: Path):
    client, _ = _make_client(monkeypatch, tmp_path)
    db_path = tmp_path / "data" / "library.db"
    lib = Library(db_path)
    lib.upsert_paper(Paper(source="openalex", source_id="openalex:W10", title="Paper Alpha", year=2025, abstract="Alpha abstract"), tag="旧分组A")
    lib.upsert_paper(Paper(source="openalex", source_id="openalex:W20", title="Paper Beta", year=2024, abstract="Beta abstract"))
    lib.close()

    # 自动迁移旧分组为课题，并在首次迁移前自动备份旧库
    r = client.get("/api/projects")
    assert r.status_code == 200
    projs = r.json()["projects"]
    assert any(p["name"] == "旧分组A" and p["paper_count"] == 1 for p in projs)
    backups = list((tmp_path / "data" / "backups").glob("auto-pre-v4-*/library.db"))
    assert len(backups) == 1 and backups[0].stat().st_size > 0

    # 创建新课题并加入两篇论文
    cr = client.post("/api/projects", json={"name": "多模态检索综述", "description": "核心调研"})
    assert cr.status_code == 201
    pid = cr.json()["project"]["id"]
    add_r = client.post(f"/api/projects/{pid}/papers", json={"paper_ids": ["openalex:W10", "openalex:W20"]})
    assert add_r.status_code == 200 and add_r.json()["added"] == 2

    # 创建三色页边批注卡片并校验列表查询与更新
    c1 = client.post("/api/annotations", json={
        "paper_id": "openalex:W10",
        "project_id": pid,
        "color": "yellow",
        "quote": "Hybrid retrieval improves recall by 12%.",
        "note": "核心结论：混合检索显著提升召回",
        "page": 3,
        "section": "4.2 Results",
        "bbox": [{"x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.25}],
    })
    assert c1.status_code == 201
    card_id = c1.json()["card"]["id"]

    listed_cards = client.get(f"/api/annotations?project_id={pid}")
    assert listed_cards.status_code == 200
    assert any(c["id"] == card_id and "Paper Alpha" in c["paper_title"] for c in listed_cards.json()["cards"])

    # 将摘录写入研究笔记并验证导出 Markdown 与 Word (.docx)
    md = (
        "# 多模态综述\n\n"
        ':::quote{"paperId":"openalex:W10","title":"Paper Alpha","page":3,"color":"yellow","note":"核心结论：混合检索显著提升召回"}\n'
        "Hybrid retrieval improves recall by 12%.\n"
        ":::\n"
    )
    exp = client.post("/api/notebooks/export", json={"title": "多模态综述", "content": md, "format": "docx"})
    assert exp.status_code == 200
    assert "wordprocessingml" in exp.headers["content-type"]
    import io
    doc = Document(io.BytesIO(exp.content))
    full_docx_text = "\n".join(p.text for p in doc.paragraphs)
    assert "Paper Alpha" in full_docx_text


def test_stream_agent_general_qa_and_expired_model_intercept(monkeypatch, tmp_path: Path):
    client, _ = _make_client(monkeypatch, tmp_path)

    # 1) 通用科研问题：直接流畅流式回答，绝不误报证据不足
    def fake_stream_general(messages, **kwargs):
        yield {"type": "content", "delta": "交叉验证（Cross-Validation）"}
        yield {"type": "content", "delta": "将数据集划分为 K 折以降低评估方差。"}
        yield {
            "type": "complete",
            "response": llm.ChatResponse(
                content="交叉验证（Cross-Validation）将数据集划分为 K 折以降低评估方差。",
                tool_calls=[],
                usage={"prompt": 50, "completion": 24, "model": "qwen-plus"},
            ),
        }

    monkeypatch.setattr(llm, "stream_chat_with_tools", fake_stream_general)
    r = client.post("/api/agent/stream", json={"message": "什么是五折交叉验证？", "model": "qwen-plus"})
    assert r.status_code == 200
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    tokens = "".join(e["delta"] for e in events if e.get("type") == "token")
    assert "交叉验证" in tokens
    assert "证据不足" not in tokens
    assert any(e.get("type") == "done" and e.get("session_id") for e in events)

    # 2) 模型过期时直接推送 model_error 事件并附带备用模型清单
    def fake_stream_expired(messages, **kwargs):
        raise llm.ModelAccessError("model_expired", "glm5.3flash", "模型 `glm5.3flash` 已失效")
        yield  # pragma: no cover

    monkeypatch.setattr(llm, "stream_chat_with_tools", fake_stream_expired)
    r2 = client.post("/api/agent/stream", json={"message": "总结本文", "model": "glm5.3flash"})
    assert r2.status_code == 200
    events2 = [json.loads(line[6:]) for line in r2.text.splitlines() if line.startswith("data: ")]
    err_ev = next(e for e in events2 if e.get("type") == "model_error")
    assert err_ev["code"] == "model_expired"
    assert err_ev["model"] == "glm5.3flash"
    assert any(m["id"] == "qwen-plus" for m in err_ev["fallback_models"])


def test_discovery_stream_reports_expired_model_non_fatal(monkeypatch, tmp_path: Path):
    from paper_agent.tools import ToolResult

    client, _ = _make_client(monkeypatch, tmp_path)

    def fake_expired(*_args, **_kwargs):
        raise llm.ModelAccessError("model_expired", "glm5.3flash", "模型 `glm5.3flash` 已失效")
        yield  # pragma: no cover

    def fake_search_tool(src_name, **kwargs):
        return ToolResult(
            tool="search",
            status="ok",
            data=[
                Paper(
                    source=src_name,
                    source_id=f"{src_name}:P1",
                    title="Hybrid Retrieval Study",
                    year=2025,
                    abstract="Hybrid retrieval improves academic paper QA.",
                )
            ],
        )

    monkeypatch.setattr(llm, "stream_chat_with_tools", fake_expired)
    monkeypatch.setattr("paper_agent.services.discovery_agent.search_source_tool", fake_search_tool)

    r = client.post("/api/discover/stream", json={"query": "hybrid retrieval", "sources": ["openalex"]})
    assert r.status_code == 200
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    m_err = next((e for e in events if e.get("type") == "model_error"), None)
    done_ev = next((e for e in events if e.get("type") == "done"), None)
    assert m_err is not None and m_err["code"] == "model_expired" and m_err["non_fatal"] is True
    assert done_ev is not None and len(done_ev["candidates"]) == 1


def test_mjs_mime_type_registered_for_pdfjs_worker():
    """Windows 上必须显式注册 .mjs 为 application/javascript，避免 PDF.js Worker 被 MIME 拦截。"""
    import mimetypes

    import paper_agent.server.app  # noqa: F401

    mime, _ = mimetypes.guess_type("pdf.worker.min-CIqJB0yW.mjs")
    assert mime in ("application/javascript", "text/javascript")


def test_notebooks_crud_quote_export_and_direct_library_ingest(monkeypatch, tmp_path: Path):
    client, _ = _make_client(monkeypatch, tmp_path)

    # 1) 直接入库（不绑定课题）
    ing = client.post("/api/library/ingest", json={
        "papers": [
            {
                "source": "arxiv",
                "source_id": "arxiv:2501.00001",
                "title": "Hybrid Retrieval under Cross-Validation",
                "authors": ["Lin Chen"],
                "year": 2025,
                "abstract": "We study 5-fold cross-validation.",
            }
        ],
        "auto_index": False,
    })
    assert ing.status_code == 200 and ing.json()["ingested"] == 1

    # 2) 创建独立研究笔记文档（内嵌结构化 :::quote 块）
    body = (
        "## 评估结论\n\n"
        ':::quote{"paperId":"arxiv:2501.00001","title":"Hybrid Retrieval under Cross-Validation","page":2,"color":"yellow","note":"需报告折间方差"}\n'
        "We evaluate hybrid retrieval with 5-fold cross-validation.\n"
        ":::\n"
    )
    saved = client.put("/api/notebooks", json={"title": "检索综述笔记", "content": body})
    assert saved.status_code == 200
    nb_id = saved.json()["notebook"]["id"]

    listed = client.get("/api/notebooks")
    assert listed.status_code == 200
    assert any(n["id"] == nb_id and n["title"] == "检索综述笔记" for n in listed.json()["notebooks"])

    # 3) 导出 Markdown 与 Word：结构化 quote 块自动转成干净的引用与批注
    md_exp = client.post("/api/notebooks/export", json={"title": "检索综述笔记", "content": body, "format": "md"})
    assert md_exp.status_code == 200
    assert ":::quote" not in md_exp.text
    assert "《Hybrid Retrieval under Cross-Validation》, p.2" in md_exp.text
    assert "批注：需报告折间方差" in md_exp.text

    docx_exp = client.post("/api/notebooks/export", json={"title": "检索综述笔记", "content": body, "format": "docx"})
    assert docx_exp.status_code == 200
    import io
    doc = Document(io.BytesIO(docx_exp.content))
    txt = "\n".join(p.text for p in doc.paragraphs)
    assert "Hybrid Retrieval under Cross-Validation" in txt and "需报告折间方差" in txt

    # 4) 删除笔记文档
    dl = client.delete(f"/api/notebooks/{nb_id}")
    assert dl.status_code == 200


def test_fast_library_lite_detail_and_fast_layout_avoid_blocking(monkeypatch, tmp_path: Path):
    """验证性能关键路径：include_index=0 与 lite=1 不触发 Chroma 扫描，fast=1 目录接口不跑全页表格解析。"""
    import paper_agent.server.deps as deps
    import paper_agent.services.fast_ingest as fast_ingest

    import pymupdf

    client, _ = _make_client(monkeypatch, tmp_path)
    pdf_path = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Fast PDF Opening Benchmark Paper\nPage one content for quick render.")
    doc.set_toc([[1, "1. Introduction", 1]])
    doc.save(str(pdf_path))
    doc.close()

    with pdf_path.open("rb") as fh:
        up = client.post("/api/papers/upload", files={"file": ("sample.pdf", fh, "application/pdf")}, data={"auto_index": "false"})
    assert up.status_code == 201
    sid = up.json()["paper"]["source_id"]

    # 禁用 VectorStore 与全页版面解析，确保快速通道零触发
    def _boom_vs(*_a, **_kw):
        raise AssertionError("fast path should not open VectorStore")

    def _boom_extract(*_a, **_kw):
        raise AssertionError("fast layout should not run full extract_markdown_with_layout")

    monkeypatch.setattr(deps, "VectorStore", _boom_vs)
    monkeypatch.setattr(fast_ingest, "extract_markdown_with_layout", _boom_extract)

    lib_res = client.get("/api/library/all?include_index=0&limit=50")
    assert lib_res.status_code == 200
    assert any(p["source_id"] == sid and p["has_local_file"] for p in lib_res.json()["papers"])

    det_res = client.get(f"/api/papers/{sid}?lite=1")
    assert det_res.status_code == 200
    det = det_res.json()
    assert det["source_id"] == sid
    assert det["has_local_file"] is True
    assert det["full_text"] is None

    lay_res = client.get(f"/api/papers/{sid}/layout?fast=1")
    assert lay_res.status_code == 200
    lay = lay_res.json()
    assert lay["total_pages"] >= 1
    assert isinstance(lay["toc"], list)
    assert lay["layout_ready"] is False

    file_res = client.get(f"/api/papers/{sid}/file")
    assert file_res.status_code == 200
    assert "max-age=" in (file_res.headers.get("cache-control") or "")


def test_agent_stream_cleans_empty_session_and_keeps_selected_quote(monkeypatch, tmp_path: Path):
    """验证流式会话持久化：空失败会话自动清理不污染历史；正常完成时 user 消息保留 selected_quote 供重载恢复。"""
    import paper_agent.server.routes.agent_stream as agent_route

    client, _ = _make_client(monkeypatch, tmp_path)

    # 1) 模拟首字前触发 model_error：不能残留 0 消息空会话
    def _fail_turn(**_kw):
        yield {"type": "model_error", "code": "expired", "model": "bad", "message": "expired"}

    monkeypatch.setattr(agent_route, "stream_agent_turn", _fail_turn)
    r_err = client.post("/api/agent/stream", json={"message": "测试中断问题", "paper_ids": ["p1"], "mode": "reader"})
    assert r_err.status_code == 200
    assert client.get("/api/agent/sessions?paper_id=p1").json()["sessions"] == []

    # 2) 模拟正常完成并附带 selected_quote：历史接口返回该会话，且用户消息保留 selected_quote
    def _ok_turn(**_kw):
        yield {"type": "token", "delta": "这是针对划词的解答。"}
        yield {"type": "done", "answer": "这是针对划词的解答。", "citations": [], "steps": [], "model": "m1"}

    monkeypatch.setattr(agent_route, "stream_agent_turn", _ok_turn)
    quote_obj = {"paper_id": "p1", "page": 3, "quote": "Cross-validation reduces variance.", "bbox": []}
    r_ok = client.post(
        "/api/agent/stream",
        json={"message": "解释这句", "paper_ids": ["p1"], "mode": "reader", "selected_quote": quote_obj},
    )
    assert r_ok.status_code == 200
    sessions = client.get("/api/agent/sessions?paper_id=p1").json()["sessions"]
    assert len(sessions) == 1
    msgs = client.get(f"/api/sessions/{sessions[0]['id']}/messages").json()["messages"]
    assert len(msgs) == 2
    assert msgs[0]["role"] == "user"
    assert msgs[0]["details"]["selected_quote"]["quote"] == "Cross-validation reduces variance."
    assert msgs[1]["role"] == "assistant"
    assert "解答" in msgs[1]["content"]


def test_agent_stream_step_end_persisted_and_research_notes_retrieval(monkeypatch, tmp_path: Path):
    """验证三项修复：
    1) stream_agent 推送 step_end 时路由正确采集并持久化 steps（含中断场景）；
    2) search_research_notes 与 search_library_chunks 都能检索用户新版研究笔记（project_drafts）
       并产出带 notebook_id 的可回跳引用；
    3) discovery / comparison 事件在会话详情中完整持久化供刷新恢复。
    """
    from paper_agent.agent.stream_agent import AgentTurnContext
    import paper_agent.server.routes.agent_stream as agent_route

    client, cfg = _make_client(monkeypatch, tmp_path)
    db_path = tmp_path / "data" / "library.db"
    lib = Library(db_path)
    lib.upsert_paper(
        Paper(
            source="arxiv",
            source_id="arxiv:2502.00001",
            title="Cross-Validation Benchmarks",
            year=2025,
            abstract="Five-fold cross-validation improves evaluation stability on medical imaging.",
        )
    )
    lib.upsert_paper(
        Paper(
            source="arxiv",
            source_id="arxiv:2502.00002",
            title="Fixed Split Pitfalls",
            year=2024,
            abstract="Fixed train/test splits suffer from high variance on small datasets.",
        )
    )
    lib.close()

    # 1) 创建一篇包含 :::quote 块的研究笔记
    nb_body = (
        "## 评估协议心得\n\n"
        "对比五折交叉验证与固定划分时，必须报告每折的标准差。\n\n"
        ':::quote{"paperId":"arxiv:2502.00001","title":"Cross-Validation Benchmarks","page":2,"color":"yellow","note":"小样本切忌只看单次划分"}\n'
        "Five-fold cross-validation stabilizes variance.\n"
        ":::\n"
    )
    nb_res = client.put("/api/notebooks", json={"title": "实验评估规范笔记", "content": nb_body})
    assert nb_res.status_code == 200
    nb_id = nb_res.json()["notebook"]["id"]

    # 直接测试 AgentTurnContext 的 search_research_notes 工具与 search_library_chunks 融合笔记
    lib = Library(db_path)
    try:
        ctx = AgentTurnContext(lib=lib, cfg=cfg)
        payload, label, status, _summary = ctx.execute_tool(
            "search_research_notes", json.dumps({"query": "五折交叉验证 标准差"})
        )
        assert status == "ok"
        assert "研究笔记" in label
        assert len(payload["research_notes"]) >= 1
        nb_hit = payload["research_notes"][0]
        assert nb_hit["notebook_id"] == nb_id
        assert "小样本切忌只看单次划分" in nb_hit["text"]
        assert any(c.get("kind") == "notebook" and c.get("notebook_id") == nb_id for c in ctx.citations)

        # 空 query 也能返回最近研究笔记概览
        ctx_recent = AgentTurnContext(lib=lib, cfg=cfg)
        recent_payload, _, recent_status, _ = ctx_recent.execute_tool("search_research_notes", "{}")
        assert recent_status == "ok"
        assert any(n["notebook_id"] == nb_id for n in recent_payload["research_notes"])

        # search_library_chunks 同步附带命中的研究笔记
        ctx_lib = AgentTurnContext(lib=lib, cfg=cfg)
        lib_payload, _, lib_status, _ = ctx_lib.execute_tool(
            "search_library_chunks", json.dumps({"query": "cross-validation 评估协议"})
        )
        assert lib_status == "ok"
        assert any(n["notebook_id"] == nb_id for n in lib_payload.get("research_notes", []))
    finally:
        lib.close()

    # 2) 验证 SSE 路由采集 step_end、comparison 与 discovery（包括 done 缺省 steps 时由 latest_steps 兜底）
    fake_comparison = {
        "id": "cmp_test1",
        "project_id": "",
        "title": "评估协议对比",
        "paper_ids": ["arxiv:2502.00001", "arxiv:2502.00002"],
        "columns": [{"key": "core_method", "label": "核心方法"}],
        "rows": [],
        "warnings": ["样本划分方式不同，请勿直接按数值排名"],
    }
    fake_discovery = {
        "queries": ["cross validation"],
        "source_status": {},
        "candidates": [{"source": "arxiv", "source_id": "arxiv:2503.99999", "title": "New Paper", "score": 9}],
        "total_hits": 1,
    }

    def _turn_with_step_end(**_kw):
        yield {"type": "step_start", "step_id": "step-0-0", "tool": "search_research_notes", "label": "正在检索笔记…"}
        yield {
            "type": "step_end",
            "step_id": "step-0-0",
            "tool": "search_research_notes",
            "label": "已查阅 1 条研究笔记",
            "status": "ok",
            "summary": "1 条笔记 · 0 条批注",
            "duration_ms": 18,
        }
        yield {"type": "comparison", "comparison": fake_comparison}
        yield {"type": "discovery", "discovery": fake_discovery}
        yield {"type": "token", "delta": "根据你的研究笔记 [1]，需要报告折间标准差。"}
        # 故意不传 steps/comparison/discovery，验证路由层从 step_end/comparison/discovery 事件里采集的兜底值
        yield {"type": "done", "answer": "根据你的研究笔记 [1]，需要报告折间标准差。", "citations": [], "model": "qwen-plus"}

    monkeypatch.setattr(agent_route, "stream_agent_turn", _turn_with_step_end)
    r = client.post("/api/agent/stream", json={"message": "我之前笔记里关于交叉验证写了什么？"})
    assert r.status_code == 200
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    done_ev = next(e for e in events if e.get("type") == "done")
    sid = done_ev["session_id"]

    msgs = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    assert len(msgs) == 2
    details = msgs[1]["details"]
    assert len(details["steps"]) == 1
    assert details["steps"][0]["label"] == "已查阅 1 条研究笔记"
    assert details["steps"][0]["duration_ms"] == 18
    assert details["comparison"]["title"] == "评估协议对比"
    assert details["discovery"]["total_hits"] == 1


def test_agent_note_writing_tools_section_replace_and_undo_snapshot(monkeypatch, tmp_path: Path):
    """验证 Agent 笔记读写工具全链路：新建、读取、按小节精准替换（保留 :::quote 摘录卡）与 SSE note_action 持久化。"""
    from paper_agent.agent.stream_agent import AgentTurnContext

    client, cfg = _make_client(monkeypatch, tmp_path)
    db_path = tmp_path / "data" / "library.db"
    lib = Library(db_path)
    try:
        ctx = AgentTurnContext(lib=lib, cfg=cfg)
        quote_fence = (
            ':::quote{"paperId":"arxiv:2501.1","title":"Demo Paper","page":2,"color":"yellow","note":"重要摘录"}\n'
            "Five-fold CV reduces variance.\n"
            ":::"
        )
        # 1) create_research_note（验证自动剥离外层 ```markdown 围栏）
        c_payload, c_label, c_status, _ = ctx.execute_tool(
            "create_research_note",
            json.dumps(
                {
                    "title": "Agent 撰写对比笔记",
                    "content_markdown": (
                        "```markdown\n"
                        "## 核心结论\n\n初始结论。\n\n"
                        f"{quote_fence}\n\n"
                        "## 方法对比\n\n| 方法 | 指标 |\n| --- | --- |\n| A | 90.1 |\n"
                        "```"
                    ),
                    "summary": "新建结构化对比笔记",
                },
                ensure_ascii=False,
            ),
        )
        assert c_status == "ok" and "新建" in c_label
        nb_id = c_payload["notebook_id"]
        assert len(ctx.note_actions) == 1 and ctx.note_actions[0]["op"] == "create"
        assert "核心结论" in c_payload["headings"] and "方法对比" in c_payload["headings"]

        # 2) read_research_note
        r_payload, _, r_status, _ = ctx.execute_tool("read_research_note", json.dumps({"notebook_id": nb_id}))
        assert r_status == "ok"
        assert not r_payload["content_markdown"].startswith("```")
        assert ":::quote" in r_payload["content_markdown"]

        # 3) update_research_note(replace_section) 仅替换「方法对比」，完整保留「核心结论」与 :::quote 摘录卡，并记录改前快照
        u_payload, _, u_status, _ = ctx.execute_tool(
            "update_research_note",
            json.dumps(
                {
                    "notebook_id": nb_id,
                    "mode": "replace_section",
                    "section_heading": "方法对比",
                    "content_markdown": "## 方法对比\n\n| 方法 | Macro-F1 |\n| --- | --- |\n| Ours | 94.5 |",
                    "summary": "更新方法对比表为最新指标",
                },
                ensure_ascii=False,
            ),
        )
        assert u_status == "ok" and u_payload["matched_section"] is True
        assert len(ctx.note_actions) == 2
        upd_act = ctx.note_actions[1]
        assert upd_act["op"] == "update" and upd_act["mode"] == "replace_section"
        assert "| A | 90.1 |" in upd_act["previous_content"]

        # 核对落库结果：保留原 :::quote 摘录卡，且表格已更新
        r2_payload, _, _, _ = ctx.execute_tool("read_research_note", json.dumps({"notebook_id": nb_id}))
        assert ":::quote" in r2_payload["content_markdown"]
        assert "初始结论。" in r2_payload["content_markdown"]
        assert "| Ours | 94.5 |" in r2_payload["content_markdown"]
        assert "| A | 90.1 |" not in r2_payload["content_markdown"]

        # 4) update_research_note(append)
        _, _, a_status, _ = ctx.execute_tool(
            "update_research_note",
            json.dumps(
                {
                    "notebook_id": nb_id,
                    "mode": "append",
                    "content_markdown": "## 待验证清单\n\n- [ ] 核对随机种子方差",
                },
                ensure_ascii=False,
            ),
        )
        assert a_status == "ok"
        r3_payload, _, _, _ = ctx.execute_tool("read_research_note", json.dumps({"notebook_id": nb_id}))
        assert "- [ ] 核对随机种子方差" in r3_payload["content_markdown"]
    finally:
        lib.close()

    # 5) 验证 /api/agent/stream 透传并持久化 note_actions（含改前快照、剔除冗余 notebook 对象）
    def fake_stream_create(messages, **kwargs):
        if len(messages) == 2:
            yield {
                "type": "complete",
                "response": llm.ChatResponse(
                    content="",
                    tool_calls=[
                        llm.ToolCall(
                            id="tc_create_1",
                            name="create_research_note",
                            arguments=json.dumps(
                                {
                                    "title": "流式新建笔记",
                                    "content_markdown": "## 背景\n\n- 要点一\n- 要点二",
                                    "summary": "整理背景要点",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage={"prompt": 40, "completion": 30, "model": "qwen-plus"},
                ),
            }
            return
        yield {"type": "content", "delta": "已为你创建《流式新建笔记》。"}
        yield {
            "type": "complete",
            "response": llm.ChatResponse(
                content="已为你创建《流式新建笔记》。",
                tool_calls=[],
                usage={"prompt": 60, "completion": 15, "model": "qwen-plus"},
            ),
        }

    monkeypatch.setattr(llm, "stream_chat_with_tools", fake_stream_create)
    r = client.post("/api/agent/stream", json={"message": "帮我新建一篇流式笔记"})
    assert r.status_code == 200
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    na_ev = next((e for e in events if e.get("type") == "note_action"), None)
    assert na_ev is not None and na_ev["action"]["title"] == "流式新建笔记"
    done_ev = next(e for e in events if e.get("type") == "done")
    msgs = client.get(f"/api/sessions/{done_ev['session_id']}/messages").json()["messages"]
    persisted_actions = msgs[1]["details"]["note_actions"]
    assert len(persisted_actions) == 1
    assert persisted_actions[0]["title"] == "流式新建笔记"
    assert "notebook" not in persisted_actions[0]


def test_notebook_polish_supports_empty_draft_and_preserves_quote_cards(monkeypatch, tmp_path: Path):
    """验证 /api/notebooks/polish 支持空笔记从零起草，并在全文改写时无损保留 :::quote 原文摘录卡。"""
    client, _ = _make_client(monkeypatch, tmp_path)

    # 1) 空笔记起草
    def fake_draft(messages, **kwargs):
        yield {"type": "content", "delta": "## 调研目标\n\n- 梳理核心方法"}
        yield {
            "type": "complete",
            "response": llm.ChatResponse(
                content="## 调研目标\n\n- 梳理核心方法",
                tool_calls=[],
                usage={"prompt": 30, "completion": 20, "model": "qwen-plus"},
            ),
        }

    monkeypatch.setattr(llm, "stream_chat_with_tools", fake_draft)
    r_empty = client.post(
        "/api/notebooks/polish",
        json={"title": "RAG 综述", "content": "", "instruction": "起草一份调研提纲", "mode": "replace"},
    )
    assert r_empty.status_code == 200
    evs1 = [json.loads(line[6:]) for line in r_empty.text.splitlines() if line.startswith("data: ")]
    done1 = next(e for e in evs1 if e.get("type") == "done")
    assert "## 调研目标" in done1["final_content"]

    # 2) 含 :::quote 摘录卡全文改写：模型保留占位符后后端无损还原原摘录卡
    quote_block = (
        ':::quote{"paperId":"arxiv:2501.9","title":"Hybrid Paper","page":3,"color":"yellow","note":"关键数据"}\n'
        "Recall improved by 12%.\n"
        ":::"
    )

    def fake_rewrite(messages, **kwargs):
        assert "[[QUOTE_CARD_1]]" in messages[-1]["content"]
        out = "## 精炼结论\n\n混合检索带来显著收益。\n\n[[QUOTE_CARD_1]]"
        yield {"type": "content", "delta": out}
        yield {
            "type": "complete",
            "response": llm.ChatResponse(content=out, tool_calls=[], usage={"prompt": 50, "completion": 30}),
        }

    monkeypatch.setattr(llm, "stream_chat_with_tools", fake_rewrite)
    r_rw = client.post(
        "/api/notebooks/polish",
        json={"title": "实验总结", "content": f"一些零散想法。\n\n{quote_block}", "instruction": "串联润色", "mode": "replace"},
    )
    assert r_rw.status_code == 200
    evs2 = [json.loads(line[6:]) for line in r_rw.text.splitlines() if line.startswith("data: ")]
    done2 = next(e for e in evs2 if e.get("type") == "done")
    assert quote_block in done2["final_content"]
    assert "[[QUOTE_CARD_1]]" not in done2["final_content"]


def test_library_filtering_sorting_and_batch_ops(monkeypatch, tmp_path: Path):
    """验证文献库筛选计数、未归课题过滤、多维排序以及批量移出课题 / 批量删除 / 批量重试获取 PDF。"""
    client, cfg = _make_client(monkeypatch, tmp_path)
    data_dir = Path(cfg["data_dir"])
    lib = Library(data_dir / "library.db")
    try:
        pdf_file = data_dir / "papers" / "p_pdf" / "paper.pdf"
        pdf_file.parent.mkdir(parents=True, exist_ok=True)
        pdf_file.write_bytes(b"%PDF-1.4\n%fake\n")

        p1 = Paper(
            source="openalex",
            source_id="W100",
            title="Fulltext Paper Alpha",
            authors=["Alice"],
            year=2023,
            citations=50,
            doi="10.1000/alpha",
            landing_page="https://doi.org/10.1000/alpha",
            abstract="Alpha abstract.",
        )
        p2 = Paper(
            source="openalex",
            source_id="W200",
            title="Retryable Paper Beta",
            authors=["Bob"],
            year=2025,
            citations=200,
            doi="10.1000/beta",
            pdf_urls=["https://example.org/beta.pdf"],
            abstract="Beta abstract.",
        )
        p3 = Paper(
            source="europepmc",
            source_id="W300",
            title="Abstract Only Paper Gamma",
            authors=["Carol"],
            year=2021,
            citations=10,
            doi="10.1000/gamma",
            abstract="Gamma abstract.",
            abstract_only=True,
        )
        lib.upsert_paper(p1)
        lib.set_status("W100", "parsed", pdf_path=str(pdf_file))
        lib.upsert_paper(p2)
        lib.set_status("W200", "download_failed", error="timeout")
        lib.upsert_paper(p3)
    finally:
        lib.close()

    # 创建课题并把 W100、W200 加入课题
    proj = client.post("/api/projects", json={"name": "测试课题"}).json()["project"]
    pid = proj["id"]
    r_add = client.post(f"/api/projects/{pid}/papers", json={"paper_ids": ["W100", "W200"], "auto_index": False})
    assert r_add.status_code == 200 and r_add.json()["added"] == 2

    # 1) 全库计数与按有全文优先排序
    r_all = client.get("/api/library/all", params={"sort": "pdf_first", "include_index": 0})
    assert r_all.status_code == 200
    body = r_all.json()
    assert body["counts"] == {
        "all": 3,
        "with_pdf": 1,
        "abstract_only": 2,
        "retryable": 1,
        "unassigned": 1,
    }
    assert body["papers"][0]["source_id"] == "W100"

    # 2) 按年份与引用数排序
    r_year = client.get("/api/library/all", params={"sort": "year_desc", "include_index": 0}).json()
    assert [p["source_id"] for p in r_year["papers"]] == ["W200", "W100", "W300"]
    r_cite = client.get("/api/library/all", params={"sort": "citations_desc", "include_index": 0}).json()
    assert [p["source_id"] for p in r_cite["papers"]] == ["W200", "W100", "W300"]

    # 3) 未归课题过滤与仅摘要过滤（验证 counts 在各 Tab 与未归课题模式下都准确一致）
    r_pdf = client.get("/api/library/all", params={"has_pdf": "true", "include_index": 0}).json()
    assert r_pdf["total"] == 1
    assert r_pdf["counts"] == {"all": 3, "with_pdf": 1, "abstract_only": 2, "retryable": 1, "unassigned": 1}

    r_unassigned = client.get("/api/library/all", params={"unassigned": "true", "include_index": 0}).json()
    assert [p["source_id"] for p in r_unassigned["papers"]] == ["W300"]
    assert r_unassigned["total"] == 1
    assert r_unassigned["counts"] == {"all": 1, "with_pdf": 0, "abstract_only": 1, "retryable": 0, "unassigned": 1}

    r_abs = client.get("/api/library/all", params={"has_pdf": "false", "include_index": 0}).json()
    assert {p["source_id"] for p in r_abs["papers"]} == {"W200", "W300"}
    assert r_abs["counts"] == {"all": 3, "with_pdf": 1, "abstract_only": 2, "retryable": 1, "unassigned": 1}

    # 未知 /api POST 返回 404 JSON 而非 StaticFiles 的 405 Method Not Allowed
    r_missing = client.post("/api/library/nonexistent-endpoint", json={})
    assert r_missing.status_code == 404

    # 4) 批量重试获取 PDF（打桩后台提交，验证只挑选无本地文件且有 pdf_urls 的 W200）
    submitted_batches: list[list[str]] = []

    class _FakeJob:
        def to_dict(self):
            return {"id": "job_fake", "kind": "fast_index", "status": "running", "result": {"total": 1}}

    def fake_submit(sids, _cfg, project_id=None):
        submitted_batches.append(list(sids))
        return _FakeJob()

    monkeypatch.setattr("paper_agent.server.routes.projects_v4._submit_fast_prepare", fake_submit)
    r_fetch = client.post("/api/library/batch-fetch", json={"paper_ids": ["W100", "W200", "W300"]})
    assert r_fetch.status_code == 202
    assert r_fetch.json()["submitted"] == 1
    assert submitted_batches == [["W200"]]
    # unassigned=True 模式下 W200 已在课题中，不重复提交
    r_fetch_unassigned = client.post("/api/library/batch-fetch", json={"unassigned": True})
    assert r_fetch_unassigned.status_code == 202
    assert r_fetch_unassigned.json()["submitted"] == 0

    # 5) 批量移出课题
    r_brm = client.post(f"/api/projects/{pid}/papers/batch-remove", json={"paper_ids": ["W100", "W200"]})
    assert r_brm.status_code == 200 and r_brm.json()["removed"] == 2
    assert client.get("/api/library/all", params={"project_id": pid, "include_index": 0}).json()["total"] == 0

    # 6) 批量删除文献
    r_bdel = client.post("/api/papers/batch-delete", json={"paper_ids": ["W200", "W300"]})
    assert r_bdel.status_code == 200
    assert set(r_bdel.json()["deleted"]) == {"W200", "W300"}
    assert client.get("/api/library/all", params={"include_index": 0}).json()["total"] == 1


def test_fetch_candidates_and_job_progress_cancel_delete(monkeypatch, tmp_path: Path):
    """验证可获取 PDF 候选分组接口、任务实时进度与协作停止/清理闭环。"""
    import threading
    import time

    from paper_agent.server import jobs as server_jobs

    client, cfg = _make_client(monkeypatch, tmp_path)
    db_path = tmp_path / "data" / "library.db"
    lib = Library(db_path)
    try:
        lib.upsert_paper(
            Paper(
                source="arxiv",
                source_id="W_FRESH",
                title="Fresh Candidate Paper",
                authors=["Alice"],
                year=2025,
                citations=30,
                pdf_urls=["https://arxiv.org/pdf/2501.00001.pdf"],
                abstract="Fresh abstract.",
            )
        )
        lib.upsert_paper(
            Paper(
                source="openalex",
                source_id="W_NET",
                title="Timeout Retryable Paper",
                authors=["Bob"],
                year=2024,
                citations=80,
                pdf_urls=["https://europepmc.org/articles/PMC123?pdf=render"],
                abstract="Network abstract.",
            )
        )
        lib.set_status("W_NET", "download_failed", error="Read timed out")
        lib.record_download_attempt("W_NET", ok=False, code="network")

        lib.upsert_paper(
            Paper(
                source="openalex",
                source_id="W_DENY",
                title="Paywalled Restricted Paper",
                authors=["Carol"],
                year=2023,
                citations=120,
                doi="10.1145/12345.67890",
                pdf_urls=["https://dl.acm.org/doi/pdf/10.1145/12345.67890"],
                abstract="Paywall abstract.",
            )
        )
        lib.set_status("W_DENY", "download_failed", error="HTTP 403 Forbidden")
        lib.record_download_attempt("W_DENY", ok=False, code="access_denied")
    finally:
        lib.close()

    # 1) 候选接口按 fresh -> transient -> restricted 排序与计数
    r_cand = client.get("/api/library/fetch-candidates")
    assert r_cand.status_code == 200
    body = r_cand.json()
    assert body["counts"] == {"total": 3, "fresh": 1, "transient": 1, "restricted": 1}
    assert [p["source_id"] for p in body["papers"]] == ["W_FRESH", "W_NET", "W_DENY"]
    assert [p["bucket"] for p in body["papers"]] == ["fresh", "transient", "restricted"]

    # 按域名关键词过滤候选
    r_host = client.get("/api/library/fetch-candidates", params={"q": "europepmc"})
    assert [p["source_id"] for p in r_host.json()["papers"]] == ["W_NET"]

    # 2) 验证批量获取任务进度、失败原因标注、协作停止与清理
    first_started = threading.Event()
    allow_first_finish = threading.Event()

    def fake_prepare(sid, _cfg, _lib, *, download_if_missing=True, progress=None):
        if progress:
            progress("download", "正在获取原文 PDF…")
        if sid == "W_FRESH":
            first_started.set()
            allow_first_finish.wait(timeout=3)
            return {"source_id": sid, "state": "ready", "index_note": "已建立 10 个语义块", "elapsed_ms": 120}
        return {
            "source_id": sid,
            "state": "abstract_only",
            "download_note": "HTTP 403 来源拒绝",
            "elapsed_ms": 95,
        }

    monkeypatch.setattr("paper_agent.server.routes.files.fast_prepare_paper", fake_prepare)
    r_start = client.post("/api/library/batch-fetch", json={"paper_ids": ["W_FRESH", "W_NET", "W_DENY"]})
    assert r_start.status_code == 202
    job_id = r_start.json()["job"]["id"]
    assert first_started.wait(timeout=3)

    # 运行中的任务不可删除（409），但可请求停止
    assert client.delete(f"/api/jobs/{job_id}").status_code == 409
    r_cancel = client.post(f"/api/jobs/{job_id}/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["job"]["result"]["cancel_requested"] is True

    allow_first_finish.set()
    deadline = time.monotonic() + 5
    final_job = None
    while time.monotonic() < deadline:
        j = client.get(f"/api/jobs/{job_id}").json()["job"]
        if j["status"] != "running":
            final_job = j
            break
        time.sleep(0.05)

    assert final_job is not None
    assert final_job["status"] == "cancelled"
    items_by_id = {it["source_id"]: it for it in final_job["result"]["items"]}
    assert items_by_id["W_FRESH"]["status"] == "done"
    assert items_by_id["W_FRESH"]["title"] == "Fresh Candidate Paper"
    assert items_by_id["W_FRESH"]["in_library"] is True
    assert items_by_id["W_NET"]["status"] == "cancelled"
    assert items_by_id["W_DENY"]["status"] == "cancelled"

    # 删除受限论文后，历史任务详情自动标记 in_library=False，候选列表自动移除
    assert client.delete("/api/papers/W_DENY").status_code == 200
    after_del = {it["source_id"]: it for it in client.get(f"/api/jobs/{job_id}").json()["job"]["result"]["items"]}
    assert after_del["W_DENY"]["in_library"] is False
    assert "W_DENY" not in [p["source_id"] for p in client.get("/api/library/fetch-candidates").json()["papers"]]

    # /api/jobs 与 /api/workbench 均按最新优先返回任务
    r_list = client.get("/api/jobs")
    assert r_list.status_code == 200
    assert r_list.json()["jobs"][0]["id"] == job_id
    r_wb = client.get("/api/workbench")
    assert any(j["id"] == job_id for j in r_wb.json()["active_jobs"])

    # 结束后允许清理记录
    assert client.delete(f"/api/jobs/{job_id}").status_code == 200
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    assert server_jobs.registry_for(cfg).get(job_id) is None


def test_discovery_fast_mode_cross_source_merge_sort_pagination_and_on_demand_score(monkeypatch, tmp_path: Path):
    """验证双模式极速直搜、跨源元数据合并、引用/热度排序、分页 offset、按需 AI 初筛以及 8 源与可选 Key 设置。"""
    from paper_agent.tools import ToolResult

    client, _ = _make_client(monkeypatch, tmp_path)

    # 1) 验证设置页 8 源开关与可选免费 Key 脱敏落盘
    r_put = client.put(
        "/api/settings",
        json={
            "sources": {"openalex": True, "semanticscholar": True, "dblp": True, "core": True},
            "source_keys": {"semanticscholar": "s2-secret-key-9999", "core": "core-secret-key-8888"},
        },
    )
    assert r_put.status_code == 200
    body = r_put.json()
    assert body["sources"]["dblp"] is True and body["sources"]["core"] is True
    assert body["source_keys"]["semanticscholar"]["has_key"] is True
    assert body["source_keys"]["semanticscholar"]["api_key_masked"] == "s2-s****9999"
    assert "s2-secret-key-9999" not in json.dumps(body)

    # 2) 极速直搜模式绝不调用 LLM，并流式推送 candidates_batch + 跨源合并元数据
    def _boom_llm(*_a, **_kw):
        raise AssertionError("fast mode must not invoke LLM")

    seen_offsets: list[int] = []

    def fake_search_tool(src_name, **kwargs):
        seen_offsets.append(kwargs.get("offset", 0))
        if src_name == "openalex":
            return ToolResult(
                tool="search_papers",
                status="ok",
                data=[
                    Paper(
                        source="openalex",
                        source_id="openalex:W_SHARED",
                        title="Shared KG Paper",
                        doi="10.1000/shared",
                        year=2024,
                        citations=120,
                        recent_citations=90,
                        pdf_urls=["https://oa.example/shared.pdf"],
                    ),
                    Paper(
                        source="openalex",
                        source_id="openalex:W_CLASSIC",
                        title="Classic Landmark Paper",
                        doi="10.1000/classic",
                        year=2017,
                        citations=5000,
                        recent_citations=20,
                    ),
                ],
            )
        if src_name == "dblp":
            return ToolResult(
                tool="search_papers",
                status="ok",
                data=[
                    Paper(
                        source="dblp",
                        source_id="dblp:conf/neurips/Shared24",
                        title="Shared KG Paper",
                        doi="10.1000/shared",
                        year=2024,
                        venue="NeurIPS",
                    )
                ],
            )
        if src_name == "huggingface":
            return ToolResult(
                tool="search_papers",
                status="ok",
                data=[
                    Paper(
                        source="huggingface",
                        source_id="huggingface:2506.00001",
                        title="Trending Frontier Paper",
                        year=2026,
                        upvotes=200,
                        pdf_urls=["https://arxiv.org/pdf/2506.00001"],
                        venue="HuggingFace Papers",
                    )
                ],
            )
        return ToolResult(tool="search_papers", status="ok", data=[])

    monkeypatch.setattr(llm, "stream_chat_with_tools", _boom_llm)
    monkeypatch.setattr("paper_agent.services.discovery_agent.search_source_tool", fake_search_tool)

    r_fast = client.post(
        "/api/discover/stream",
        json={
            "query": "knowledge graph",
            "mode": "fast",
            "sort": "citations",
            "sources": ["openalex", "dblp", "huggingface"],
            "max_per_source": 25,
            "page": 1,
        },
    )
    assert r_fast.status_code == 200
    evs = [json.loads(line[6:]) for line in r_fast.text.splitlines() if line.startswith("data: ")]
    assert any(e.get("type") == "candidates_batch" for e in evs)
    done = next(e for e in evs if e.get("type") == "done")
    assert done["mode"] == "fast"
    assert len(done["candidates"]) == 3
    # 引用排序：Classic (5000) 应排第一
    assert done["candidates"][0]["source_id"] == "openalex:W_CLASSIC"
    # Shared KG Paper 跨 OpenAlex + DBLP 合并后应同时具备 venue="NeurIPS"、citations=120 与两个 matched_sources
    shared = next(c for c in done["candidates"] if c["doi"] == "10.1000/shared")
    assert shared["venue"] == "NeurIPS"
    assert shared["citations"] == 120
    assert set(shared["matched_sources"]) == {"openalex", "dblp"}

    # 按近期热度排序：高 upvotes 新论文应冲到前排
    r_hot = client.post(
        "/api/discover/stream",
        json={
            "query": "knowledge graph",
            "mode": "fast",
            "sort": "hot",
            "sources": ["openalex", "dblp", "huggingface"],
            "max_per_source": 25,
            "page": 2,
        },
    )
    assert r_hot.status_code == 200
    hot_evs = [json.loads(line[6:]) for line in r_hot.text.splitlines() if line.startswith("data: ")]
    hot_done = next(e for e in hot_evs if e.get("type") == "done")
    assert hot_done["page"] == 2
    assert 25 in seen_offsets  # 第 2 页正确传递 offset=25
    assert hot_done["candidates"][0]["source_id"] in ("huggingface:2506.00001", "openalex:W_CLASSIC")

    # 3) 按需 AI 初筛接口 POST /api/discover/score
    def fake_score_llm(*_args, **_kwargs):
        yield {
            "type": "content",
            "delta": json.dumps({
                "items": [{"id": "openalex:W_SHARED", "score": 9, "reason": "直接研究知识图谱嵌入压缩，高度契合。"}]
            }),
        }

    monkeypatch.setattr(llm, "stream_chat_with_tools", fake_score_llm)
    r_score = client.post(
        "/api/discover/score",
        json={
            "query": "knowledge graph",
            "candidates": [
                {"source_id": "openalex:W_SHARED", "source": "openalex", "title": "Shared KG Paper", "year": 2024, "citations": 120},
            ],
        },
    )
    assert r_score.status_code == 200
    sc_body = r_score.json()
    assert sc_body["ok"] is True
    assert sc_body["scored_count"] == 1
    assert sc_body["scores"]["openalex:W_SHARED"]["score"] == 9
    assert "高度契合" in sc_body["scores"]["openalex:W_SHARED"]["reason"]





