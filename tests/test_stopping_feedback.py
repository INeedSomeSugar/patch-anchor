"""Stopping saves provider calls without turning a visible pass into a repair verdict."""

import json

import pytest
from fastapi.testclient import TestClient

from repofix.api import StartRequest
from repofix.cases import all_cases, get_case
from repofix.cli import main
from repofix.engine import AgentEngine, create_run
from repofix.evaluation import write_report
from repofix.experiments import Experiments
from repofix.providers import ReplayProvider
from repofix.storage import atomic_json
from repofix.workspace import Workspace

POLICY = "layered_stop_v1"
BAD_TEST = """import unittest
from project.core import rolling_average
class GeneratedHypothesis(unittest.TestCase):
    def test_wrong_expectation(self):
        self.assertEqual(rolling_average([1, 2, 3], 2), [])
"""


def tool(name, args, key):
    return {
        "id": key,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


class Script:
    model = "scripted-stop-regression-not-a-model"

    def __init__(self, steps):
        self.steps, self.calls = steps, 0

    def complete(self, messages, tools, max_tokens):
        assert "class IndependentTests" not in json.dumps(messages)
        index = self.calls
        self.calls += 1
        calls = self.steps[index] if index < len(self.steps) else []
        return {
            "message": {"role": "assistant", "content": None, "tool_calls": calls},
            "usage": {},
        }


def repaired_steps():
    return [
        [
            tool("replace_text", edit, f"fix_{i}")
            for i, edit in enumerate(get_case("rolling_average")["replay_edits"])
        ],
        [tool("run_tests", {}, "test")],
    ]


@pytest.mark.parametrize("case_id", [case["id"] for case in all_cases()])
def test_stop_policy_completes_all_original_replays_without_summary_call(settings, store, case_id):
    state = create_run(store, case_id, feedback_policy=POLICY)
    result = AgentEngine(settings, store).run(state.run_id)
    assert result.status == "verified" and result.grade["passed"]
    assert result.stop_reason == "trusted_tests_passed"
    assert result.turns == 5  # Old replay makes a sixth provider call for a prose summary.
    assert not result.pending_calls


def test_first_pass_cancels_later_mutations_and_test_writes_in_the_same_batch(settings, store):
    steps = repaired_steps()
    edit = get_case("rolling_average")["replay_edits"][0]
    steps[-1] += [
        tool(
            "replace_text",
            {"path": edit["path"], "old": edit["new"], "new": edit["old"]},
            "must_cancel_source",
        ),
        tool(
            "write_test",
            {"path": "tests/test_agent_wrong.py", "content": BAD_TEST},
            "must_cancel_test",
        ),
    ]
    provider = Script(steps)
    state = create_run(store, "rolling_average", feedback_policy=POLICY)
    result = AgentEngine(settings, store).run(state.run_id, provider)
    assert result.status == "verified" and provider.calls == 2
    assert result.tool_calls == 2
    event = next(e for e in store.events(state.run_id) if e["kind"] == "stopped")
    assert event["cancelled_call_ids"] == ["must_cancel_source", "must_cancel_test"]
    assert not (store.directory(state.run_id) / "repository/tests/test_agent_wrong.py").exists()


def test_generated_conflict_is_retained_and_stops_without_another_provider_call(settings, store):
    steps = repaired_steps()
    steps.insert(
        1,
        [
            tool(
                "write_test",
                {
                    "path": "tests/test_agent_wrong.py",
                    "content": BAD_TEST,
                },
                "hypothesis",
            )
        ],
    )
    provider = Script(steps)
    state = create_run(store, "rolling_average", feedback_policy=POLICY)
    result = AgentEngine(settings, store).run(state.run_id, provider)
    assert result.status == "needs_review" and provider.calls == 3
    assert result.stop_reason == "generated_test_conflict"
    assert result.final_public["trusted"]["passed"] and result.grade["passed"]
    assert not result.final_public["agent_generated"]["passed"]
    assert (
        Workspace(store.directory(state.run_id)).read_file("tests/test_agent_wrong.py")["content"]
        == BAD_TEST
    )


def test_hidden_failure_after_visible_pass_is_failed_and_never_used_for_more_repairs(
    settings, store
):
    edit = get_case("rolling_average")["replay_edits"][0]
    # The ordinary window calculation passes both visible examples, but lacks type validation.
    incomplete = (
        "def rolling_average(values, window):\n"
        "    return [sum(values[i:i + window]) / window\n"
        "            for i in range(len(values) - window + 1)]\n"
    )
    provider = Script(
        [
            [tool("replace_text", {**edit, "new": incomplete}, "incomplete")],
            [tool("run_tests", {}, "visible")],
        ]
    )
    state = create_run(store, "rolling_average", feedback_policy=POLICY)
    result = AgentEngine(settings, store).run(state.run_id, provider)
    assert result.final_public["passed"] and not result.grade["passed"]
    assert result.status == "failed" and provider.calls == 2
    assert result.stop_reason == "trusted_tests_passed"
    assert "IndependentTests" not in json.dumps(result.messages)


def test_failed_public_tests_still_allow_execution_feedback_and_repair(settings, store):
    edit = get_case("rolling_average")["replay_edits"][0]
    provider = Script(
        [
            [tool("run_tests", {}, "still_broken")],
            [tool("replace_text", edit, "fix")],
            [tool("run_tests", {}, "repaired")],
        ]
    )
    state = create_run(store, "rolling_average", feedback_policy=POLICY)
    result = AgentEngine(settings, store).run(state.run_id, provider)
    assert result.status == "verified" and provider.calls == 3
    assert not json.loads(result.messages[3]["content"])["trusted"]["passed"]


@pytest.mark.parametrize("kind", ["unchanged_source", "infrastructure_failure"])
def test_noneligible_test_results_do_not_trigger_early_stop(settings, store, monkeypatch, kind):
    state = create_run(store, "rolling_average", feedback_policy=POLICY)
    steps = [[tool("run_tests", {}, "test")]] if kind == "unchanged_source" else repaired_steps()
    fake = {
        "ok": True,
        "passed": True,
        "trusted": {"passed": True, "tests_run": 2},
        "requires_spec_review": False,
        "reason": None if kind == "unchanged_source" else "cleanup_not_verified",
    }
    from repofix.engine import execute_tool

    def injected(*args, **kwargs):
        return fake if args[1]["function"]["name"] == "run_tests" else execute_tool(*args, **kwargs)

    monkeypatch.setattr("repofix.engine.execute_tool", injected)
    provider = Script(steps)
    result = AgentEngine(settings, store).run(state.run_id, provider)
    assert result.stop_reason is None and provider.calls == len(steps) + 1
    assert result.grade is not None


def test_stop_intent_survives_failed_grading_and_resumes_without_provider_or_cancelled_edit(
    settings, store, monkeypatch
):
    steps = repaired_steps()
    steps[-1].append(
        tool(
            "write_test",
            {
                "path": "tests/test_agent_late.py",
                "content": BAD_TEST,
            },
            "cancelled",
        )
    )
    state = create_run(store, "rolling_average", feedback_policy=POLICY)
    engine = AgentEngine(settings, store)

    def interrupted(*args):
        raise OSError("simulated interruption during grading")

    monkeypatch.setattr(engine, "_grade", interrupted)
    failed = engine.run(state.run_id, Script(steps))
    assert failed.status == "error" and failed.stop_reason == "trusted_tests_passed"
    assert not failed.pending_calls
    # Exercise the earlier crash window too: stop was saved but cancellation had not been saved.
    failed.pending_calls = [steps[-1][-1]]
    store.save(failed)
    monkeypatch.setattr("repofix.engine.ReplayProvider", lambda *a: pytest.fail("provider created"))
    final = AgentEngine(settings, store).run(state.run_id)
    assert final.status == "verified" and final.turns == 2 and final.tool_calls == 2
    assert not final.pending_calls
    assert not (store.directory(state.run_id) / "repository/tests/test_agent_late.py").exists()


def test_stop_policy_persists_through_pause_and_single_patch_semantics_are_preserved(
    settings, store
):
    state = create_run(store, "rolling_average", feedback_policy=POLICY)
    provider = Script(repaired_steps())
    paused = AgentEngine(settings, store).run(state.run_id, provider, pause_after_turns=1)
    assert paused.status == "paused" and paused.stop_reason is None
    final = AgentEngine(settings, store).run(state.run_id, provider)
    assert final.status == "verified" and provider.calls == 2
    single = create_run(store, "rolling_average", strategy="single_patch", feedback_policy=POLICY)
    other = Script(repaired_steps())
    result = AgentEngine(settings, store).run(single.run_id, other)
    assert result.status == "verified" and other.calls == 1 and result.stop_reason is None


def test_stop_policy_is_frozen_in_new_experiments_and_separately_reported(
    settings, store, tmp_path
):
    experiments = Experiments(settings)
    plan = experiments.create(
        ["csv_records"], ["feedback"], 1, "replay", ReplayProvider.model, feedback_policy=POLICY
    )
    assert plan["manifest"]["feedback_policy"] == POLICY
    report = experiments.run(plan["experiment_id"])
    assert report["groups"][0]["feedback_policy"] == POLICY
    assert report["groups"][0]["real_model_repair_rate"] is None
    old = create_run(store, "csv_records")
    new = create_run(store, "csv_records", feedback_policy=POLICY)
    grouped = write_report([old, new], tmp_path / "groups.json")
    assert len(grouped["groups"]) == 2
    # A modified binding is rejected even when the experiment itself is intact.
    run_id = report["trials"][0]["run_id"]
    path = experiments.runs.directory(run_id) / "run.json"
    data = json.loads(path.read_text("utf-8"))
    data["feedback_policy"] = "layered_v1"
    atomic_json(path, data)
    with pytest.raises(ValueError, match="binding_mismatch"):
        experiments.summary(plan["experiment_id"])


def test_cli_and_api_accept_opt_in_while_defaults_remain_unchanged(settings, monkeypatch, capsys):
    assert StartRequest(case_id="csv_records").feedback_policy == "layered_v1"
    monkeypatch.setenv("REPOFIX_DATA_DIR", str(settings.data_dir))
    assert main(["run", "--case", "csv_records", "--feedback-policy", POLICY]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["feedback_policy"] == POLICY and data["turns"] == 5
    # Actual API forwarding and execution are covered in test_api.py.
    from repofix.api import create_app

    with TestClient(create_app(settings)) as client:
        response = client.post("/api/runs", json={"case_id": "bad", "feedback_policy": POLICY})
        assert response.status_code == 400
        assert (
            client.post(
                "/api/runs",
                json={
                    "case_id": "csv_records",
                    "feedback_policy": "invalid",
                },
            ).status_code
            == 422
        )
