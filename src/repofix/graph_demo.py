"""Optional StateGraph orchestration of the existing durable, guarded Agent loop.

One node advances one model turn and its prior pending tool batch. The original
RunStore remains authoritative for transactions, budgets, stopping and grading.
"""

from typing import TypedDict

from .engine import AgentEngine
from .schema import TERMINAL_STATUSES


class GraphState(TypedDict):
    run_id: str
    status: str
    turns: int
    nodes: int


def build_graph(engine: AgentEngine, provider=None):
    from langgraph.graph import END, START, StateGraph

    def advance(state: GraphState):
        result = engine.run(state["run_id"], provider=provider, pause_after_turns=1)
        return {"status": result.status, "turns": result.turns, "nodes": state["nodes"] + 1}

    def route(state: GraphState):
        if state["status"] == "paused":
            return "advance"
        return "finish"

    def finish(state: GraphState):
        # The engine, not the graph or model summary, owns independent grading.
        saved = engine.store.load(state["run_id"])
        return {"status": saved.status, "turns": saved.turns}

    graph = StateGraph(GraphState)
    graph.add_node("advance", advance)
    graph.add_node("finish", finish)
    graph.add_edge(START, "advance")
    graph.add_conditional_edges("advance", route, {"advance": "advance", "finish": "finish"})
    graph.add_edge("finish", END)
    return graph.compile()


def run_graph(engine: AgentEngine, run_id: str, provider=None):
    saved = engine.store.load(run_id)
    if saved.status in TERMINAL_STATUSES:
        return {"run_id": run_id, "status": saved.status, "turns": saved.turns, "nodes": 0}
    return build_graph(engine, provider).invoke(
        {"run_id": run_id, "status": saved.status, "turns": saved.turns, "nodes": 0},
        config={"recursion_limit": 64},
    )
