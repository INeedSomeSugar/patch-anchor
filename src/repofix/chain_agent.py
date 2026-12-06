"""RepoFix's standard LangChain agent."""

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import AgentMiddleware, hook_config

from .framework import RepairSession, RepoFixChatModel


class RepairMiddleware(AgentMiddleware):
    def __init__(self, session: RepairSession):
        self.session = session

    @hook_config(can_jump_to=["end"])
    def before_model(self, state: AgentState, runtime):
        if not self.session.may_call_model(state["messages"]):
            return {"jump_to": "end"}
        return None

    def wrap_tool_call(self, request, handler):
        return self.session.wrap_tool_call(request, handler)


def build_agent(session: RepairSession, checkpointer):
    return create_agent(
        RepoFixChatModel(session),
        tools=session.tools(),
        middleware=[RepairMiddleware(session)],
        checkpointer=checkpointer,
    )
