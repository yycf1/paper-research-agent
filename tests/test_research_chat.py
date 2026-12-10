"""Unified research chat keeps evidence scope and explicit save approval."""

import json
from types import SimpleNamespace

import pytest

from paper_agent.llm import ChatResponse, ToolCall
from paper_agent.rag.research_evidence import Claim, EvidenceBank
from paper_agent.rag.vectorstore import Hit
from paper_agent.agent.scope import PaperScope
from paper_agent.server import agent_jobs, deps
from paper_agent.services.assistant import AssistantReply
from paper_agent.services.search import Candidate, PreviewResult

from test_api import _client, _paper, _seed

SCOPE = ["openalex:W1", "openalex:W2"]


def _call(name, **args):
    return ChatResponse(None, [ToolCall("call", name, json.dumps(args, ensure_ascii=False))])


def _draft(*claims, missing=()):
    return ChatResponse(json.dumps({"claims": claims, "missing": missing}, ensure_ascii=False))


def _review(messages, **kwargs):
    items = json.loads(messages[-1]["content"])
    if "accepted" in items:
        return json.dumps({"missing": items["missing"]}), {}
    return json.dumps({"verdicts": [{"id": row["id"], "status": "supported"} for row in items]}), {}


def test_auto_compare_continues_same_message_after_scope_selection(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    calls = []

    def compare(topic, ids, **kwargs):
        calls.append((topic, ids))
        return {"papers": [], "comparability": {"pairs": []}}

    monkeypatch.setattr(deps, "run_compare", compare)
    monkeypatch.setattr("paper_agent.llm.chat_with_tools", lambda messages, **kwargs: _draft()
                        if messages[-1]["role"] == "tool" else _call("compare_papers", query=messages[-1]["content"]))
    question = "比较这几篇论文的实验设置"
    preview = client.post("/api/chat", json={"message": question, "action": "auto"}).json()
    assert preview["needs_papers"] is True
    assert not calls
    sid = preview["session_id"]
    history = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    assert history[-1]["details"]["needs_papers"]
    body = {"message": " altered by client ", "action": "auto", "session_id": sid,
            "paper_ids": SCOPE, "resume_message_id": preview["message_id"]}
    assert client.post("/api/chat", json={**body, "paper_ids": SCOPE[:1]}).status_code == 400
    compared = client.post("/api/chat", json=body).json()
    assert compared["message_id"] == preview["message_id"]
    assert compared["action"] == "compare"
    assert calls == [(question, SCOPE)]
    history = client.get(f"/api/sessions/{sid}/messages").json()
    assert history["paper_ids"] == SCOPE
    assert len(history["messages"]) == 2
    assert history["messages"][0]["content"] == question
    assert history["messages"][0]["details"]["paper_ids"] == SCOPE
    assert not history["messages"][1]["details"].get("needs_papers")
    assert client.post("/api/chat", json=body).status_code == 409


def test_auto_compare_uses_previous_citations_for_clear_reference(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(deps, "handle_message", lambda *args, **kwargs: AssistantReply(
        "qa", "These are the two papers.", sources=[{"paper_id": paper_id} for paper_id in SCOPE]))
    monkeypatch.setattr(deps, "run_compare", lambda topic, ids, **kwargs: {"papers": [], "received": ids})
    def decide(messages, **kwargs):
        if messages[-1]["role"] == "tool":
            return _draft()
        assert all(pid in messages[0]["content"] for pid in SCOPE)
        return _call("compare_papers", query=messages[-1]["content"], paper_ids=SCOPE)
    monkeypatch.setattr("paper_agent.llm.chat_with_tools", decide)
    first = client.post("/api/chat", json={"message": "已有研究"}).json()
    result = client.post("/api/chat", json={"message": "比较这两篇", "action": "auto",
                                            "session_id": first["session_id"]}).json()
    assert result["comparison"]["received"] == SCOPE
    assert result["paper_ids"] is None


def test_auto_search_save_writes_only_approved_selection(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    client = _client(monkeypatch, tmp_path)
    candidates = [_paper("arxiv:new-a", "Candidate A"), _paper("arxiv:new-b", "Candidate B"),
                  _paper("arxiv:new-c", "Candidate C")]
    monkeypatch.setattr("paper_agent.llm.chat_with_tools", lambda *_, **__: _call(
        "discover_papers", query="graph search", count=2, select_for_save=True))
    monkeypatch.setattr(deps, "search_sources", lambda *_args, **_kwargs: PreviewResult(
        candidates=[Candidate(paper) for paper in candidates] + [Candidate(_paper(SCOPE[0], "Graph Neural Survey"), SCOPE[0])]))
    found = client.post("/api/chat", json={"message": "找两篇图检索论文并保存", "action": "auto"}).json()
    assert found["search_preview"]["recommended_ids"] == [candidates[0].source_id, candidates[1].source_id]
    assert all(not lib.get(paper.source_id) for paper in candidates)
    sid, message_id = found["session_id"], found["message_id"]
    url = f"/api/chat/{sid}/messages/{message_id}/save-papers"
    assert client.post(url, json={"paper_ids": ["arxiv:unpreviewed"]}).status_code == 400
    assert client.post(url, json={"paper_ids": SCOPE[:1]}).status_code == 400
    choice = {"paper_ids": [candidates[1].source_id]}
    receipt = client.post(url, json=choice).json()
    assert receipt["saved"] == [{"title": candidates[1].title, "source_id": candidates[1].source_id}]
    assert lib.get(candidates[1].source_id)
    assert not lib.get(candidates[0].source_id)
    assert not lib.get(candidates[2].source_id)
    assert client.post(url, json=choice).json() == receipt
    assert client.post(url, json={"paper_ids": [candidates[0].source_id]}).status_code == 409
    history = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    assert history[-1]["details"]["search_preview"]["receipt"] == receipt
    lib.close()


def test_auto_task_handoff_limits_execution_to_selected_paper(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    command = "继续完善这篇论文的复现，检查上一次实验结果。"
    calls = []

    def submit(task, **kwargs):
        calls.append((task, kwargs["anchor"], kwargs["allowed_paper_ids"]))
        return SimpleNamespace(id="test-task")

    monkeypatch.setattr(agent_jobs, "submit_web", submit)
    monkeypatch.setattr("paper_agent.llm.chat_with_tools", lambda *_, **__: _call("prepare_reproduction"))
    no_scope = client.post("/api/chat", json={"message": command, "action": "auto"}).json()
    assert no_scope["intent"] == "clarify"
    assert calls == []
    scoped = client.post("/api/chat", json={"message": command, "action": "auto", "paper_ids": SCOPE[:1]}).json()
    assert scoped["repro_preview"]["paper_id"] == SCOPE[0]
    assert calls == []
    url = f"/api/chat/{scoped['session_id']}/messages/{scoped['message_id']}/confirm-reproduction"
    assert client.post(url).json()["task_id"] == "test-task"
    assert client.post(url).json()["task_id"] == "test-task"
    assert calls == [(command, SCOPE[0], SCOPE[:1])]
    persisted = client.get(f"/api/sessions/{scoped['session_id']}/messages").json()["messages"]
    assert persisted[-1]["details"]["task_id"] == "test-task"


@pytest.mark.parametrize("question,answer", [
    ("你能做什么", "我能检索论文和核对原文。"),
    ("什么是消融实验", "消融实验通过移除或替换组件来评估其贡献。"),
])
def test_direct_research_reply_never_opens_the_index(monkeypatch, tmp_path, question, answer):
    client = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(deps, "retriever", lambda: pytest.fail("direct response opened index"))
    monkeypatch.setattr("paper_agent.llm.chat_with_tools", lambda *_, **__: _draft({"text": answer, "kind": "general"}))
    monkeypatch.setattr("paper_agent.llm.chat", _review)
    result = client.post("/api/chat", json={"action": "auto", "message": question}).json()
    assert result["reply"] == answer
    assert result["retrieval_calls"] == 0
    assert {call["stage"] for call in result["telemetry"]["calls"]} == {"agent.decision", "research.verify"}


def test_selection_reads_catalogue(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(deps, "retriever", lambda: pytest.fail("metadata request opened index"))
    monkeypatch.setattr("paper_agent.llm.chat_with_tools", lambda messages, **_: ChatResponse('{"show_scope":true}')
                        if messages[-1]["role"] == "tool" else _call("read_scope"))
    result = client.post("/api/chat", json={"action": "auto", "message": "我选了哪些论文", "paper_ids": SCOPE[:1]}).json()
    assert "Graph Neural Survey" in result["reply"]
    assert "Cooking" not in result["reply"]


@pytest.mark.parametrize("bad_claim,status", [
    ("测试集有 240 张图。", "insufficient"),
    ("准确率为 90 秒。", "insufficient"),
    ("变量 A 导致性能提高。", "conflict"),
    ("该论文使用 CIFAR-10。", "invalid_binding"),
    ("该论文使用 ImageNet。", "stale_id"),
])
def test_partial_answer_keeps_dataset_snapshot(monkeypatch, tmp_path, bad_claim, status):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    calls = []
    excerpt = """Evaluation used ORIGA and REFUGE2.
| Metric | Value | Unit |
| Accuracy | 90 | % |
变量 A 与性能相关，实验未证明因果关系。"""

    def retrieve(query, *, paper_ids, **kwargs):
        assert paper_ids == SCOPE[:1]
        calls.append(query)
        return [Hit(SCOPE[0], "Paper", "Experiments", 0, excerpt, 0, "original-chunk", mode="fulltext")]

    monkeypatch.setattr(deps, "retriever", lambda: SimpleNamespace(store=SimpleNamespace(count=lambda: 1), retrieve=retrieve))

    def decide(messages, **kwargs):
        if messages[-1]["role"] != "tool":
            return _call("retrieve_evidence", query="datasets test split")
        eid = json.loads(messages[-1]["content"])["data"]["evidence"][0]["evidence_id"]
        return _draft({"text": "实验使用 ORIGA 和 REFUGE2。", "kind": "paper", "field": "数据集",
                       "paper_ids": SCOPE[:1], "evidence_ids": [eid]},
                      {"text": bad_claim, "kind": "paper", "paper_ids": SCOPE[1:] if status == "invalid_binding" else SCOPE[:1],
                       "evidence_ids": ["previous-turn-id" if status == "stale_id" else eid]}, missing=["测试集划分"])

    def review(messages, **kwargs):
        items = json.loads(messages[-1]["content"])
        if isinstance(items, dict):
            assert "ORIGA" in items["accepted"][0]["text"]
            return json.dumps({"missing": ["测试集划分"]}), {}
        assert all(row["excerpts"][0]["text"] == excerpt for row in items)
        return json.dumps({"verdicts": [{"id": row["id"], "status": status if row["text"] == bad_claim else "supported"}
                                        for row in items]}), {}

    monkeypatch.setattr("paper_agent.llm.chat_with_tools", decide)
    monkeypatch.setattr("paper_agent.llm.chat", review)
    body = {"message": "这篇论文用了哪些数据集、怎么划分测试集？", "action": "auto", "paper_ids": SCOPE[:1]}
    result = client.post("/api/chat", json=body).json()
    assert "ORIGA 和 REFUGE2。 [1]" in result["reply"]
    assert "测试集划分：现有资料未能确认" in result["reply"] and bad_claim not in result["reply"]
    assert result["citation_check"]["initial_verdicts"] == ["supported", "invalid_binding" if status == "stale_id" else status]
    assert len(calls) == 2
    assert result["sources"][0]["chunks"][0]["text"] == excerpt
    sid = result["session_id"]
    monkeypatch.setattr(deps, "retriever", lambda: pytest.fail("history attempted retrieval"))
    history = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    assert history[-1]["sources"] == result["sources"]
    assert history[-1]["details"]["claims"] == result["claims"]


def test_pdf_page_is_bound_to_the_original_file_version(monkeypatch, tmp_path):
    import pymupdf

    lib = _seed(tmp_path)
    client = _client(monkeypatch, tmp_path)
    cfg = deps.load_config()
    path = tmp_path / "data" / "papers" / "openalex_W1" / "paper.pdf"
    path.parent.mkdir(parents=True)
    excerpt = "We evaluate both datasets on separate test sets held out from training."
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 50), excerpt)
        pdf.save(path)
    lib.set_status(SCOPE[0], "parsed", pdf_path=str(path))
    bank = EvidenceBank(lib, cfg, PaperScope(lib, allowed_paper_ids=SCOPE[:1]))
    evidence = bank.add(paper_id=SCOPE[0], title="Graph Neural Survey", chunk_id="chunk-1", text=excerpt,
                        section="Experiments", page=1, kind="fulltext")
    version = evidence["file_sha256"]
    assert evidence["page"] == 1 and version
    url = f"/api/papers/{SCOPE[0]}/file"
    assert client.get(f"{url}-status", params={"version": version}).json()["matches_version"]
    assert client.get(url, params={"version": version}).status_code == 200
    path.write_bytes(b"replacement")
    assert not client.get(f"{url}-status", params={"version": version}).json()["matches_version"]
    assert client.get(url, params={"version": version}).status_code == 409
    lib.close()


def test_missing_reviewer_verdict_keeps_other_supported_claims(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    bank = EvidenceBank(lib, {}, PaperScope(lib, allowed_paper_ids=SCOPE[:1]))
    entry = bank.add(paper_id=SCOPE[0], title="Graph Neural Survey", chunk_id="chunk-1", text="We use ORIGA.",
                     section="Experiments", page=0, kind="abstract")
    def claim(text):
        return Claim(text=text, kind="paper", paper_ids=SCOPE[:1], evidence_ids=[entry["evidence_id"]])
    monkeypatch.setattr("paper_agent.llm.chat", lambda *_, **__: ('{"verdicts":[{"id":1,"status":"supported"}]}', {}))
    assert bank.review([claim("使用了 ORIGA。"), claim("使用了 REFUGE2。")]) == ["supported", "review_error"]
    lib.close()
