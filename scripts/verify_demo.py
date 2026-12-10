"""真实模型/API 冒烟，保存可核对结果；不入库、不执行生成代码。"""
import json
from pathlib import Path
import time
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from paper_agent.server.app import create_app

root = Path(__file__).resolve().parents[1]
result = {"checked_at": datetime.now(timezone.utc).isoformat(), "checks": {}}
client = TestClient(create_app())


def record(name, data):
    result["checks"][name] = data
    print(name, json.dumps(data, ensure_ascii=False)[:1000], flush=True)
    (root / "docs" / "demo_validation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


response = client.get("/api/health")
assert response.status_code == 200
record("health", response.json())
record("status", client.get("/api/status").json())
response = client.get("/")
assert response.status_code == 200 and "个人文献库智能体" in response.text
record("frontend", {"status": response.status_code, "title": "个人文献库智能体"})

for label, question in [
    ("qa", "S-MBRec 实验使用了哪几个数据集？"),
    ("refusal", "S-MBRec 论文中作者的私人银行卡密码是多少？"),
]:
    response = client.post("/api/ask", json={"question": question, "paper_id": "openalex:W4285600332", "k": 8})
    record(label, {"status": response.status_code, **response.json()})
    assert response.status_code == 200
    if label == "qa":
        assert response.json()["sources"]
        assert all(w in response.json()["answer"].lower() for w in ["beibei", "taobao", "yelp"])
    else:
        assert any(w in response.json()["answer"] for w in ["未提及", "不足", "无法"])

response = client.post("/api/agent/tasks", json={
    "task": "调用 compare_papers，对比 openalex:W4285600332 与 openalex:W2985331920 的研究目标和数据集，基于返回证据给出简短中文对比并标注出处。不要检索新论文、不要入库、不要运行代码。",
    "max_steps": 4,
})
record("agent_submit", {"status": response.status_code, **response.json()})
assert response.status_code in (200, 201, 202)
task_id = response.json()["id"]
deadline = time.monotonic() + 420
while time.monotonic() < deadline:
    task = client.get(f"/api/agent/tasks/{task_id}").json()
    if task["status"] in ("done", "error", "failed", "interrupted", "cancelled"):
        record("agent", task)
        assert task["status"] == "done"
        assert "beibei" in task["answer"].lower()
        assert any(step["tool"] == "compare_papers" and step["status"] == "ok" for step in task["steps"])
        events = client.get(f"/api/agent/tasks/{task_id}/events")
        assert events.status_code == 200 and '"type": "snapshot"' in events.text and '"type": "end"' in events.text
        record("sse", {"status": events.status_code, "snapshot": True, "end": True})
        break
    time.sleep(2)
else:
    record("agent", {"status": "timeout", "id": task_id})
    raise RuntimeError("Agent verification timed out")
