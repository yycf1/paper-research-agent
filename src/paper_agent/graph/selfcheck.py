"""LangGraph 自检图：两节点线性图，验证编排框架在本机可导入、可执行。

`pa doctor` 用它做最小图执行检查——真实处理流水线见 pipeline.py，
这里的职责只是快速回答「LangGraph 依赖是否可用」，不承载业务。
"""

from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, START, StateGraph


class SelfcheckState(TypedDict):
    message: str
    steps: list[str]


def _prepare(state: SelfcheckState) -> dict:
    return {"steps": state["steps"] + ["prepare"]}


def _finish(state: SelfcheckState) -> dict:
    return {
        "message": f"langgraph ok ({len(state['steps']) + 1} steps)",
        "steps": state["steps"] + ["finish"],
    }


def build_selfcheck_graph():
    graph = StateGraph(SelfcheckState)
    graph.add_node("prepare", _prepare)
    graph.add_node("finish", _finish)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "finish")
    graph.add_edge("finish", END)
    return graph.compile()


def run_graph_selfcheck() -> dict:
    return build_selfcheck_graph().invoke({"message": "", "steps": []})
