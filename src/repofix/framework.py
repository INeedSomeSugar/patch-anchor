"""Framework message adapter, shared run lifecycle, and tool recovery."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    ToolMessage,
    convert_to_messages,
    convert_to_openai_messages,
)
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from pydantic import PrivateAttr

from .engine import AgentEngine
from .feedback import restore_transaction_id
from .providers import DeepSeekProvider, Provider, ProviderError, ReplayProvider
from .schema import LAYERED_POLICIES, TERMINAL_STATUSES, RunState, ToolIntent
from .storage import sha256
from .tools import Arguments, tool_schemas, tool_types
from .workspace import PolicyError, Workspace, content_manifest

MUTATIONS = {"replace_text", "write_test", "restore_checkpoint"}


class RecoveryUncertain(RuntimeError):
    """An interrupted external effect or two inconsistent durable records."""


class BudgetExhausted(RuntimeError):
    """A deadline crossed between the routing node and dispatch."""


def wire_messages(messages: list[BaseMessage]) -> list[dict]:
    wire = convert_to_openai_messages(messages)
    for message in wire:
        # 保持现有 Chat Completions 供应商的角色、空内容及工具响应格式。
        if message["role"] == "tool":
            message.pop("name", None)
        elif message.get("tool_calls") and message["content"] == "":
            message["content"] = None
    return wire


def assistant_message(raw: dict, index: int, usage: dict | None = None) -> AIMessage:
    try:
        message = convert_to_messages([raw])[0]
    except (TypeError, ValueError, KeyError):
        raise ProviderError("provider_invalid_tool_call_message") from None
    if not isinstance(message, AIMessage):
        raise ProviderError("provider_invalid_assistant_message")
    if message.invalid_tool_calls or len(message.tool_calls) != len(raw.get("tool_calls") or []):
        raise ProviderError("provider_invalid_tool_arguments_json")
    if any(
        not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", call["id"] or "") for call in message.tool_calls
    ):
        raise ProviderError("provider_invalid_tool_call_id")
    message.id = f"repofix-ai-{index}"
    if usage:
        prompt, completion, total = (
            usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        if all(type(value) is int and value >= 0 for value in (prompt, completion, total)):
            message.usage_metadata = {
                "input_tokens": prompt,
                "output_tokens": completion,
                "total_tokens": total,
            }
    return message


class RepoFixChatModel(BaseChatModel):
    _session: RepairSession = PrivateAttr()

    def __init__(self, session: RepairSession):
        super().__init__()
        self._session = session

    @property
    def _llm_type(self) -> str:
        return "repofix-provider"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        # StructuredTool 与供应商 schema 由同一组 Pydantic 定义生成。
        # 保留原实验的 schema 描述及 JSON 字段，避免改变提示变量。
        names = [convert_to_openai_tool(tool)["function"]["name"] for tool in tools]
        return self.bind(tool_names=names, **kwargs)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop=None,
        run_manager=None,
        *,
        tool_names: list[str] | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        reply = self._session.complete(messages, tool_names or [])
        return ChatResult(generations=[ChatGeneration(message=reply)])


class RepairSession:
    """Use RunStore as write-ahead evidence for the graph's external side effects."""

    def __init__(self, engine, state, case, provider, pause_after_turns):
        self.engine: AgentEngine = engine
        self.state: RunState = state
        self.case = case
        self.provider: Provider | None = provider
        self.owned_provider: DeepSeekProvider | None = None
        self.workspace = Workspace(engine.store.directory(state.run_id))
        self.started = time.monotonic()
        self.prior = state.elapsed_seconds
        self.start_turn = state.turns
        self.pause_after_turns = pause_after_turns
        self.resuming_pause = False
        self.layered = state.feedback_policy in LAYERED_POLICIES

    def elapsed(self) -> float:
        return self.prior + time.monotonic() - self.started

    def save(self) -> None:
        self.state.elapsed_seconds = round(self.elapsed(), 3)
        self.engine.store.save(self.state)

    def model_history(self) -> list[dict]:
        return [message for message in self.state.messages if message["role"] == "assistant"]

    def may_call_model(self, messages: list[BaseMessage]) -> bool:
        state = self.state
        if sum(isinstance(message, AIMessage) for message in messages) < len(self.model_history()):
            # 模型结果先于图消息落盘时，重放已计费的同一条响应。
            return True
        if state.stop_reason or state.status in TERMINAL_STATUSES:
            return False
        if state.strategy == "single_patch" and self.workspace.diff():
            return False
        pause_file = self.workspace.run_dir / "pause.request"
        if (
            self.resuming_pause
            or pause_file.exists()
            or (self.pause_after_turns and state.turns - self.start_turn >= self.pause_after_turns)
        ):
            interrupt({"reason": "pause_requested", "turn": state.turns})
            self.resuming_pause = False
            pause_file.unlink(missing_ok=True)
        reason = self.engine._budget_reason(state, self.started, self.prior)
        if not reason and (state.provider_attempts or 0) >= state.limits.max_turns:
            reason = "turn_limit"
        if reason:
            self.exhaust(reason)
        return reason is None

    def exhaust(self, reason: str) -> None:
        self.state.status, self.state.error_code = "budget_exhausted", reason
        self.save()

    def complete(self, messages: list[BaseMessage], tool_names: list[str]) -> AIMessage:
        state = self.state
        history = self.model_history()
        index = sum(isinstance(message, AIMessage) for message in messages)
        if index == len(history) - 1:
            return assistant_message(history[index], index, state.usage[-1])
        if index != len(history) or state.pending_calls or state.inflight_tool:
            raise RecoveryUncertain("framework_model_cursor_mismatch")
        if self.provider is None:
            if state.provider == "replay":
                self.provider = ReplayProvider(self.case)
            else:
                self.owned_provider = DeepSeekProvider(self.engine.settings)
                self.owned_provider.client.timeout = min(
                    self.engine.settings.request_timeout,
                    max(0.01, state.limits.max_seconds - self.elapsed()),
                )
                self.owned_provider.discover()
                self.provider = self.owned_provider
        if state.model and state.model != self.provider.model:
            raise ProviderError("provider_model_changed_on_resume")
        state.model = self.provider.model
        state.elapsed_seconds = round(self.elapsed(), 3)
        schema_by_name = {
            item["function"]["name"]: item for item in tool_schemas(layered=self.layered)
        }
        remaining = state.limits.max_seconds - self.elapsed()
        if remaining <= 0:
            raise BudgetExhausted("time_limit")
        reply = self.engine._complete(
            state,
            self.provider,
            wire_messages(messages),
            [schema_by_name[name] for name in tool_names],
            remaining,
        )
        self.engine._accept_model_reply(state, reply)
        return assistant_message(reply["message"], index, state.usage[-1])

    def _tool(self, name: str, schema: type[Arguments], description: str) -> StructuredTool:
        def execute(**_validated_args) -> str:
            # middleware/ToolNode 先核对框架调用与原始请求，再允许底层执行。
            call = self.state.pending_calls[0]
            if not self.state.inflight_tool or call["function"]["name"] != name:
                raise RecoveryUncertain("framework_tool_cursor_mismatch")
            result = self.engine._execute_pending_tool(
                self.state, self.workspace, call, self.state.limits.max_seconds - self.elapsed()
            )
            return json.dumps(result, ensure_ascii=False)

        return StructuredTool(
            name=name,
            description=description,
            args_schema=schema,
            func=execute,
            handle_validation_error="tool_rejected",
        )

    def tools(self) -> list[StructuredTool]:
        return [
            self._tool(name, schema, description)
            for name, (schema, description) in tool_types(self.layered).items()
        ]

    def _verify_mutation(self, request: ToolCallRequest, before: dict[str, str]) -> None:
        call = request.tool_call
        current = content_manifest(self.workspace.root)
        for path in before.keys() | current.keys():
            if before.get(path) == current.get(path):
                continue
            if call["name"] == "restore_checkpoint" and path.startswith("project/"):
                key = restore_transaction_id(call["id"], call["args"].get("checkpoint_id"), path)
            elif path == call["args"].get("path"):
                key = call["id"]
            else:
                raise RecoveryUncertain("mutation_changed_unrelated_path")
            try:
                record = json.loads(self.workspace.transaction_path(key).read_text("utf-8"))
                matches = (
                    record["path"] == path
                    and record["before_sha256"] == before.get(path)
                    and record["after_sha256"] == current.get(path)
                )
            except (OSError, ValueError, KeyError, TypeError):
                matches = False
            if not matches:
                raise RecoveryUncertain("mutation_receipt_does_not_match_workspace")

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage:
        state = self.state
        call = request.tool_call
        call_id, name = call["id"], call["name"]
        original = next(
            (
                item
                for message in reversed(self.model_history())
                for item in message.get("tool_calls") or []
                if item["id"] == call_id
            ),
            None,
        )
        if (
            original is None
            or call
            not in assistant_message(
                {"role": "assistant", "content": None, "tool_calls": [original]}, 0
            ).tool_calls
        ):
            raise RecoveryUncertain("framework_tool_request_mismatch")

        def response(content: str) -> ToolMessage:
            return ToolMessage(
                content=content, tool_call_id=call_id, name=name, id=f"repofix-tool-{call_id}"
            )

        def rejected(reason: str) -> ToolMessage:
            return response(json.dumps({"ok": False, "error": reason}, ensure_ascii=False))

        for message in reversed(state.messages):
            if message.get("tool_call_id") == call_id:
                state.reused_tool_results += 1
                self.save()
                return response(message["content"])
        if state.stop_reason or state.status in TERMINAL_STATUSES:
            return rejected("tool_cancelled")
        if not state.pending_calls or state.pending_calls[0] != original:
            raise RecoveryUncertain("framework_tool_order_mismatch")

        digest = sha256(json.dumps(original, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        intent = state.inflight_tool
        if intent is not None:
            if intent.call_id != call_id or intent.request_sha256 != digest:
                raise RecoveryUncertain("inflight_tool_request_mismatch")
            if name == "run_tests":
                # 进程可能已启动或完成。缺少结果及清理凭证时禁止重新派发。
                raise RecoveryUncertain("interrupted_test_execution")
            if intent.before_manifest is not None:
                self._verify_mutation(request, intent.before_manifest)

        # 调用预算只消耗新的待执行槽位。已落盘的结果可以直接补回图状态。
        remaining = state.limits.max_seconds - self.elapsed()
        if remaining <= 0 or state.tool_calls >= state.limits.max_tool_calls:
            self.exhaust("time_limit" if remaining <= 0 else "tool_call_limit")
            return rejected("tool_cancelled")
        if intent is None:
            before = content_manifest(self.workspace.root) if name in MUTATIONS else None
            state.inflight_tool = intent = ToolIntent(
                call_id=call_id, request_sha256=digest, before_manifest=before
            )
        state.elapsed_seconds = round(self.elapsed(), 3)
        self.engine._record_tool_attempt(state, call_id)
        if request.tool is None:
            result = {"ok": False, "error": "unknown_tool"}
        else:
            returned = handler(request)
            if not isinstance(returned, ToolMessage) or returned.tool_call_id != call_id:
                raise RecoveryUncertain("framework_tool_result_mismatch")
            result = (
                {"ok": False, "error": "tool_rejected", "detail": "ValidationError"}
                if returned.status == "error"
                else json.loads(returned.content)
            )
        if not result.get("ok") and intent.before_manifest is not None:
            if content_manifest(self.workspace.root) != intent.before_manifest:
                raise RecoveryUncertain("mutation_result_missing_for_changed_workspace")
        if name == "run_tests" and any(
            (layer or {}).get("cleanup_verified") is False
            for layer in (result, result.get("trusted"), result.get("agent_generated"))
        ):
            raise RecoveryUncertain("test_process_cleanup_unverified")
        self.engine._accept_tool_result(state, self.workspace, original, result, self.elapsed())
        return response(state.messages[-1]["content"])

    def finish(self) -> None:
        state = self.state
        if state.status in TERMINAL_STATUSES:
            return
        if state.stop_reason:
            self.engine._finish_stopped(state, self.workspace)
        else:
            if state.pending_calls or state.inflight_tool:
                raise RecoveryUncertain("framework_finished_with_pending_tools")
            if state.strategy == "single_patch" and self.workspace.diff():
                state.result_summary = "单次补丁已提交，执行独立评分。"
            else:
                if state.messages[-1]["role"] != "assistant":
                    raise RecoveryUncertain("framework_final_response_missing")
                state.result_summary = state.messages[-1].get("content") or "模型结束任务。"
            self.engine._grade(state, self.workspace)
        self.save()


def _run_checkpointed(session: RepairSession, on_update: Callable[[str], None] | None) -> None:
    state = session.state
    if state.agent == "langchain":
        from .chain_agent import build_agent
    else:
        from .graph_agent import build_agent

    filename = session.workspace.run_dir / "agent.sqlite"
    # 每次启动重建图与工具，使用同一 thread_id 读取可跨进程恢复的图状态。
    with SqliteSaver.from_conn_string(str(filename)) as checkpointer:
        graph = build_agent(session, checkpointer)
        config = {
            "configurable": {"thread_id": state.run_id},
            "max_concurrency": 1,
            "recursion_limit": 4 * state.limits.max_turns + 16,
        }
        saved = graph.get_state(config)
        if not saved.values:
            if state.turns or state.tool_calls or state.inflight_tool or state.provider_attempts:
                raise RecoveryUncertain("framework_checkpoint_missing_after_progress")
            graph_input = {"messages": convert_to_messages(state.messages)}
        elif saved.interrupts:
            session.resuming_pause = True
            graph_input = Command(resume="continue")
        elif saved.next:
            graph_input = None
        else:
            session.finish()
            return
        if on_update is None:
            graph.invoke(graph_input, config, durability="sync")
        else:
            updates = graph.stream(graph_input, config, stream_mode="updates", durability="sync")
            for update in updates:
                for node in update:
                    on_update(node)
        if graph.get_state(config).interrupts:
            state.status = "paused"
            session.engine.store.event(state.run_id, "paused", turn=state.turns)
        else:
            session.finish()


def run_framework(
    engine: AgentEngine,
    state: RunState,
    case: dict,
    provider: Provider | None,
    pause_after_turns: int,
    on_update: Callable[[str], None] | None,
) -> RunState:
    session = RepairSession(engine, state, case, provider, pause_after_turns)
    try:
        session.workspace.verify_integrity(state.manifest)
        state.status, state.error_code = "running", None
        # 上次基线执行失败时，可重新预检 runner；此时尚未发送模型请求。
        if not state.messages:
            state.baseline = None
        session.save()
        if engine._prepare(state, session.workspace, case):
            with tracing_context(enabled=False):
                _run_checkpointed(session, on_update)
    except RecoveryUncertain as exc:
        session.state = engine.store.load(state.run_id)
        session.state.status, session.state.error_code = "recovery_uncertain", str(exc)
    except BudgetExhausted as exc:
        session.exhaust(str(exc))
    except ProviderError as exc:
        state.status, state.error_code = "error", str(exc)
    except (PolicyError, sqlite3.DatabaseError) as exc:
        session.state = engine.store.load(state.run_id)
        state = session.state
        if isinstance(exc, sqlite3.DatabaseError):
            state.status, state.error_code = "recovery_uncertain", "framework_checkpoint_error"
        elif state.inflight_tool:
            state.status, state.error_code = "recovery_uncertain", "inflight_workspace_integrity"
        else:
            state.status, state.error_code = "error", "workspace_policy_violation"
    except Exception as exc:
        # 保存失败时以内存之前的持久态为准。未提交结果留给恢复检查。
        session.state = engine.store.load(state.run_id)
        session.state.status, session.state.error_code = "error", f"internal_{type(exc).__name__}"
    finally:
        if session.owned_provider is not None:
            session.owned_provider.close()

    state = session.state
    if state.error_code and state.status in {"error", "recovery_uncertain"}:
        engine.store.event(state.run_id, state.status, code=state.error_code)
    session.save()
    engine._write_summary(state)
    return state
