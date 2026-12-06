"""RepoFix's explicit LangGraph repair loop."""

from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, AnyMessage
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.prebuilt import ToolNode

from .framework import RepairSession, RepoFixChatModel


class RepairState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    next_step: Literal["model", "grade"]
    status: str


def build_agent(session: RepairSession, checkpointer):
    tools = session.tools()
    model = RepoFixChatModel(session).bind_tools(tools)

    def prepare_turn(state: RepairState) -> dict:
        allowed = session.may_call_model(state["messages"])
        return {"next_step": "model" if allowed else "grade"}

    def call_model(state: RepairState) -> dict:
        return {"messages": [model.invoke(state["messages"])]}

    def after_model(state: RepairState) -> Literal["tools", "grade"]:
        message = state["messages"][-1]
        return "tools" if isinstance(message, AIMessage) and message.tool_calls else "grade"

    def grade(state: RepairState) -> dict:
        session.finish()
        return {"status": session.state.status}

    graph = StateGraph(RepairState)
    graph.add_node("prepare_turn", prepare_turn)
    graph.add_node("model", call_model)
    graph.add_node(
        "tools", ToolNode(tools, wrap_tool_call=session.wrap_tool_call, handle_tool_errors=False)
    )
    graph.add_node("grade", grade)
    graph.add_edge(START, "prepare_turn")
    graph.add_conditional_edges(
        "prepare_turn", lambda state: state["next_step"], {"model": "model", "grade": "grade"}
    )
    graph.add_conditional_edges("model", after_model)
    graph.add_edge("tools", "prepare_turn")
    graph.add_edge("grade", END)
    return graph.compile(checkpointer=checkpointer)
