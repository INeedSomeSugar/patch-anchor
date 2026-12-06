"""Shared-provider, checkpoint and side-effect regressions for both framework agents."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from repofix.cases import get_case
from repofix.cli import main
from repofix.engine import AgentEngine, create_run, public_state
from repofix.schema import Limits
from repofix.storage import RunStore

pytest.importorskip("langchain")
pytest.importorskip("langgraph.checkpoint.sqlite")


@pytest.fixture(params=["langchain", "langgraph"])
def agent(request):
    return request.param


def call(name, arguments, call_id):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class Script:
    model = "scripted-framework-test"

    def __init__(self, steps, *, total_tokens=20):
        self.steps = steps
        self.total_tokens = total_tokens
        self.inputs = []

    def complete(self, messages, tools, max_tokens):
        index = sum(message["role"] == "assistant" for message in messages)
        self.inputs.append(messages)
        assert [message["role"] for message in messages[:2]] == ["system", "user"]
        assert "Initial public tests:" in messages[1]["content"]
        assert "class IndependentTests" not in json.dumps(messages)
        assert all(tool["type"] == "function" for tool in tools)
        assert "shell" not in {tool["function"]["name"] for tool in tools}
        tests = next(tool["function"] for tool in tools if tool["function"]["name"] == "run_tests")
        assert tests["parameters"]["additionalProperties"] is False
        assert max_tokens == 1800
        calls = self.steps[index] if index < len(self.steps) else []
        return {
            "message": {
                "role": "assistant",
                "content": None if calls else "完成",
                "tool_calls": calls,
            },
            "usage": {
                "prompt_tokens": self.total_tokens - 1,
                "completion_tokens": 1,
                "total_tokens": self.total_tokens,
            },
            "finish_reason": "tool_calls" if calls else "stop",
        }


class RestoreScript:
    model = "scripted-restore-test"

    def complete(self, messages, tools, max_tokens):
        edits = get_case("merge_intervals")["replay_edits"]
        turn = sum(message["role"] == "assistant" for message in messages)
        if turn == 3:
            checkpoint = next(m for m in messages if m.get("tool_call_id") == "snapshot")
            checkpoint_id = json.loads(checkpoint["content"])["checkpoint_id"]
            calls = [call("restore_checkpoint", {"checkpoint_id": checkpoint_id}, "restore")]
        else:
            rollback = [{**edit, "old": edit["new"], "new": edit["old"]} for edit in edits]
            calls = {
                0: [call("replace_text", edit, f"fix_{i}") for i, edit in enumerate(edits)],
                1: [call("run_tests", {}, "snapshot")],
                2: [call("replace_text", edit, f"break_{i}") for i, edit in enumerate(rollback)],
                4: [call("run_tests", {}, "check_restore")],
            }.get(turn, [])
        return {"message": {"role": "assistant", "content": "", "tool_calls": calls}}


def test_failed_public_tests_reach_model_and_second_edit_is_graded(agent, settings, store):
    edit = get_case("rolling_average")["replay_edits"][0]
    wrong = "def rolling_average(values, window):\n    return []\n"
    provider = Script(
        [
            [call("replace_text", {**edit, "new": wrong}, "first_edit")],
            [call("run_tests", {}, "bad_tests")],
            [call("replace_text", {**edit, "old": wrong}, "retry")],
            [call("run_tests", {}, "good_tests")],
        ]
    )
    run = create_run(store, "rolling_average", agent=agent)
    result = AgentEngine(settings, store).run(run.run_id, provider)
    assert result.status == "verified", result.error_code
    failed = provider.inputs[2][-1]
    assert failed["role"] == "tool" and failed["tool_call_id"] == "bad_tests"
    assert json.loads(failed["content"])["trusted"]["failures"] == 2
    assert json.loads(provider.inputs[-1][-1]["content"])["trusted"]["passed"]
    assert result.final_public["passed"] and result.grade["passed"]
    assert result.turns == result.provider_attempts == 5
    assert result.tool_calls == 4 and result.observed_tokens == 100
    assert public_state(result)["duplicate_tool_attempts"] == 0


def test_stream_pause_persists_typed_messages_and_resumes_from_same_thread(agent, settings, store):
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
    from langgraph.checkpoint.sqlite import SqliteSaver

    provider = Script([[call("list_files", {}, "first")]])
    run = create_run(store, "csv_records", agent=agent)
    updates = []
    paused = AgentEngine(settings, store).run(
        run.run_id, provider, pause_after_turns=1, on_update=updates.append
    )
    assert paused.status == "paused" and paused.turns == paused.tool_calls == 1
    assert "tools" in updates and "__interrupt__" in updates
    with SqliteSaver.from_conn_string(str(store.directory(run.run_id) / "agent.sqlite")) as saver:
        checkpoint = saver.get_tuple({"configurable": {"thread_id": run.run_id}})
        messages = checkpoint.checkpoint["channel_values"]["messages"]
        assert [type(message) for message in messages] == [
            SystemMessage,
            HumanMessage,
            AIMessage,
            ToolMessage,
        ]
        assert messages[2].usage_metadata["total_tokens"] == 20
        assert messages[2].tool_calls[0]["id"] == messages[3].tool_call_id == "first"
    result = AgentEngine(settings, RunStore(store.root)).run(run.run_id, provider)
    assert result.status == "failed" and result.turns == 2
    assert result.grade is not None and result.tool_calls == 1 and not result.pending_calls


@pytest.mark.parametrize(
    ("limits", "reason", "turns", "tools"),
    [
        (Limits(max_turns=1), "turn_limit", 1, 1),
        (Limits(max_tool_calls=2), "tool_call_limit", 1, 2),
        (Limits(max_observed_tokens=1000), "observed_token_limit", 1, 3),
    ],
)
def test_budget_terminates_without_more_model_requests(
    agent, settings, store, limits, reason, turns, tools
):
    provider = Script(
        [[call("list_files", {}, f"read_{i}") for i in range(tools)]], total_tokens=1100
    )
    if reason == "tool_call_limit":
        provider.steps[0].append(call("list_files", {}, "cancelled"))
    run = create_run(store, "csv_records", agent=agent, limits=limits)
    result = AgentEngine(settings, store).run(run.run_id, provider)
    assert result.status == "budget_exhausted" and result.error_code == reason
    assert result.provider_attempts == result.turns == len(provider.inputs) == turns
    assert result.tool_calls == tools and "cancelled" not in result.tool_attempts
    assert result.grade is None


def test_time_budget_stops_before_model(agent, settings, store):
    run = create_run(store, "csv_records", agent=agent, limits=Limits(max_seconds=10))
    run.elapsed_seconds = 10
    store.save(run)
    result = AgentEngine(settings, store).run(run.run_id, Script([]))
    assert (result.status, result.error_code) == ("budget_exhausted", "time_limit")
    assert result.provider_attempts == result.tool_calls == 0


def test_duplicate_call_id_is_rejected_before_second_dispatch(agent, settings, store):
    earlier = call("list_files", {}, "reused")
    later = call("read_file", {"path": "project/core.py"}, "reused")
    run = create_run(store, "csv_records", agent=agent)
    result = AgentEngine(settings, store).run(run.run_id, Script([[earlier], [later]]))
    assert (result.status, result.error_code) == (
        "error",
        "provider_invalid_or_duplicate_tool_call",
    )
    assert result.tool_attempts == {"reused": 1}


def test_tool_schemas_and_execution_keep_repository_and_shell_boundaries(agent, settings, store):
    run = create_run(store, "csv_records", agent=agent)
    original = get_case(run.case_id)["files"]["project/core.py"]
    provider = Script(
        [
            [
                call("read_file", {"path": "../independent_tests/test_heldout.py"}, "outside"),
                call("read_file", {"path": ".env"}, "secret"),
                call("run_tests", {"command": "arbitrary"}, "command_arg"),
                call("shell", {"command": "arbitrary"}, "no_shell"),
                call(
                    "replace_text",
                    {"path": "project/core.py", "old": original, "new": "import subprocess\n"},
                    "import",
                ),
                call(
                    "write_test", {"path": "tests/test_public.py", "content": "pass\n"}, "protected"
                ),
            ]
        ]
    )
    result = AgentEngine(settings, store).run(run.run_id, provider)
    assert result.status == "failed" and result.turns == 2
    output = {
        message["tool_call_id"]: json.loads(message["content"])
        for message in provider.inputs[-1]
        if message["role"] == "tool"
    }
    assert output["no_shell"] == {"ok": False, "error": "unknown_tool"}
    assert all(
        value["error"] == "tool_rejected" for key, value in output.items() if key != "no_shell"
    )
    assert (store.directory(run.run_id) / "repository/project/core.py").read_text(
        "utf-8"
    ) == original
    assert not result.grade["source_changed"]


def test_early_stop_cancels_rest_of_batch_in_order(agent, settings, store):
    edit = get_case("rolling_average")["replay_edits"][0]
    provider = Script(
        [
            [call("replace_text", edit, "fix")],
            [
                call("run_tests", {}, "passing"),
                call("replace_text", {**edit, "old": edit["new"], "new": edit["old"]}, "late"),
            ],
        ]
    )
    run = create_run(store, "rolling_average", agent=agent, feedback_policy="layered_stop_v1")
    result = AgentEngine(settings, store).run(run.run_id, provider)
    assert result.status == "verified" and result.stop_reason == "trusted_tests_passed"
    assert len(provider.inputs) == result.tool_calls == 2
    assert "late" not in result.tool_attempts and not result.pending_calls
    stopped = next(event for event in store.events(run.run_id) if event["kind"] == "stopped")
    assert stopped["cancelled_call_ids"] == ["late"]


# 使用独立进程真实退出。不会运行 finally，也不会替图提交下一步 checkpoint。
CRASH = r"""
import json
import os
import sys
from pathlib import Path

from repofix import engine
from repofix.config import Settings
from repofix.storage import RunStore

root, run_id, mode = sys.argv[1:]
store = RunStore(Path(root))
directory = store.directory(run_id)
original_replace, original_tool = os.replace, engine.execute_tool

def replace(source, target):
    target = Path(target)
    if target == directory / "repository/project/core.py" and mode == "during_mutation":
        os._exit(76)
    if target == directory / "repository/project/core.py" and mode == "during_restore":
        inflight = store.load(run_id).inflight_tool
        if inflight and inflight.call_id == "restore":
            original_replace(source, target)
            os._exit(76)
    if target == directory / "run.json":
        data = json.loads(Path(source).read_text("utf-8"))
        mutation_result = (
            data["messages"] and data["messages"][-1].get("tool_call_id") == "replay_3_0"
        )
        if mode == "during_result_commit" and mutation_result:
            os._exit(76)
        if mode == "after_result_commit" and mutation_result:
            original_replace(source, target)
            os._exit(76)
        if mode == "after_model_commit" and data["turns"] == 1 and data["tool_calls"] == 0:
            original_replace(source, target)
            os._exit(76)
    return original_replace(source, target)

def execute(workspace, call, *args, **kwargs):
    result = original_tool(workspace, call, *args, **kwargs)
    if mode == "after_test_execution" and call["function"]["name"] == "run_tests":
        os._exit(76)
    return result

os.replace = replace
engine.execute_tool = execute
provider = None
if mode == "during_restore":
    sys.path.insert(0, str(Path.cwd() / "tests"))
    from test_framework_agents import RestoreScript
    provider = RestoreScript()
engine.AgentEngine(Settings(Path(root)), store).run(run_id, provider)
"""


def crash(store, run, mode):
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", CRASH, str(store.root), run.run_id, mode],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    assert result.returncode == 76, result.stderr
    return store.load(run.run_id)


@pytest.mark.parametrize("mode", ["during_mutation", "during_result_commit", "after_result_commit"])
def test_mutation_and_result_commit_failure_windows(agent, settings, store, monkeypatch, mode):
    run = create_run(store, "rolling_average", agent=agent)
    saved = crash(store, run, mode)
    source = store.directory(run.run_id) / "repository/project/core.py"
    edit = get_case(run.case_id)["replay_edits"][0]
    assert source.read_text("utf-8") == (edit["old"] if mode == "during_mutation" else edit["new"])
    assert saved.tool_calls == (5 if mode == "after_result_commit" else 4)
    assert bool(saved.inflight_tool) is (mode != "after_result_commit")
    writes = []
    original_replace = os.replace

    def watch_replace(origin, target):
        if Path(target) == source:
            writes.append(target)
        return original_replace(origin, target)

    monkeypatch.setattr(os, "replace", watch_replace)
    result = AgentEngine(settings, RunStore(store.root)).run(run.run_id)
    assert result.status == "verified", result.error_code
    assert result.provider_attempts == 6 and not result.pending_calls
    assert len(writes) == int(mode == "during_mutation")
    assert result.tool_attempts["replay_3_0"] == (1 if mode == "after_result_commit" else 2)
    assert result.reused_tool_results == int(mode == "after_result_commit")
    assert result.tool_calls == 6 and result.inflight_tool is None


def test_committed_model_reply_is_reused_without_an_additional_provider_call(
    agent, settings, store
):
    run = create_run(store, "rolling_average", agent=agent)
    saved = crash(store, run, "after_model_commit")
    assert saved.turns == saved.provider_attempts == 1 and saved.pending_calls
    result = AgentEngine(settings, RunStore(store.root)).run(run.run_id)
    assert result.status == "verified" and result.turns == result.provider_attempts == 6


def test_test_process_with_uncommitted_result_is_not_retried(agent, settings, store):
    run = create_run(store, "rolling_average", agent=agent)
    saved = crash(store, run, "after_test_execution")
    assert saved.inflight_tool.call_id == "replay_2_0"
    result = AgentEngine(settings, RunStore(store.root)).run(run.run_id)
    assert (
        result.status == "recovery_uncertain" and result.error_code == "interrupted_test_execution"
    )
    assert public_state(result)["uncertain_tool_call_id"] == "replay_2_0"
    assert result.tool_attempts == saved.tool_attempts and result.provider_attempts == 3
    assert AgentEngine(settings, store).run(run.run_id).status == "recovery_uncertain"


def test_mutation_with_unrecognized_workspace_is_not_retried(agent, settings, store):
    run = create_run(store, "rolling_average", agent=agent)
    saved = crash(store, run, "during_result_commit")
    source = store.directory(run.run_id) / "repository/project/core.py"
    source.write_text("def rolling_average(values, window):\n    return [0]\n", encoding="utf-8")
    result = AgentEngine(settings, store).run(run.run_id)
    assert result.status == "recovery_uncertain"
    assert result.error_code == "mutation_receipt_does_not_match_workspace"
    assert result.tool_attempts == saved.tool_attempts


def test_missing_checkpoint_with_progress_does_not_restart(agent, settings, store):
    run = create_run(store, "csv_records", agent=agent)
    paused = AgentEngine(settings, store).run(run.run_id, pause_after_turns=1)
    assert paused.status == "paused"
    database = store.directory(run.run_id) / "agent.sqlite"
    database.rename(database.with_suffix(".missing"))
    result = AgentEngine(settings, store).run(run.run_id)
    assert result.status == "recovery_uncertain"
    assert result.error_code == "framework_checkpoint_missing_after_progress"
    assert result.provider_attempts == paused.provider_attempts


def test_recovery_completes_partly_restored_source_checkpoint(agent, settings, store, monkeypatch):
    run = create_run(store, "merge_intervals", agent=agent)
    saved = crash(store, run, "during_restore")
    assert saved.inflight_tool.call_id == "restore" and len(saved.checkpoints) == 1
    repo = store.directory(run.run_id) / "repository"
    original_replace = os.replace
    writes = []

    def watch_replace(source, target):
        if Path(target).parent == repo / "project":
            writes.append(Path(target).name)
        return original_replace(source, target)

    monkeypatch.setattr(os, "replace", watch_replace)
    result = AgentEngine(settings, store).run(run.run_id, RestoreScript())
    assert result.status == "verified", result.error_code
    assert result.tool_attempts["restore"] == 2 and writes == ["utils.py"]


def test_cli_evaluation_compares_three_agents_and_measures_recovery(
    settings, monkeypatch, tmp_path
):
    monkeypatch.setenv("REPOFIX_DATA_DIR", str(settings.data_dir))
    report_file = tmp_path / "comparison.json"
    assert (
        main(
            [
                "evaluate",
                "--agents",
                "native",
                "langchain",
                "langgraph",
                "--cases",
                "csv_records",
                "--recovery-probe",
                "--out",
                str(report_file),
            ]
        )
        == 0
    )
    report = json.loads(report_file.read_text("utf-8"))
    assert report["scenario"] == "interrupt_after_first_tool_result"
    assert [group["agent"] for group in report["groups"]] == ["native", "langchain", "langgraph"]
    assert len({row["patch_sha256"] for row in report["runs"]}) == 1
    for group in report["groups"]:
        assert group["fault_recovery_success_rate"] == group["public_test_pass_rate"] == 1
        assert group["independent_test_pass_rate"] == 1 and group["model_calls"] == 0
        assert group["real_model_repair_rate"] is group["observed_tokens"] is None
        assert group["tool_calls"] == 6 and group["duplicate_tool_attempts"] == 0
        assert group["budget_compliance"]["tool_calls"] == {"observed": 1, "within": 1}
        assert group["reused_tool_results"] == int(group["agent"] != "native")
