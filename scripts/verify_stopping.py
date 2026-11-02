"""Freeze and compare scripted stopping scenarios in real Docker, with no model calls."""

import argparse
import json
import uuid
from pathlib import Path

from repofix.cases import case_fingerprint, get_case
from repofix.config import Settings
from repofix.docker_runner import DockerRunner
from repofix.engine import AgentEngine, create_run
from repofix.evaluation import code_fingerprint, write_report
from repofix.providers import ReplayProvider
from repofix.schema import Limits
from repofix.storage import RunStore, sha256, utc_now
from repofix.workspace import Workspace

from .export_evidence import export
from .verify_evidence import verify

BAD_TEST = """import unittest
from project.core import rolling_average
class GeneratedHypothesis(unittest.TestCase):
    def test_wrong_expectation(self):
        self.assertEqual(rolling_average([1, 2, 3], 2), [])
"""
INCOMPLETE = (
    "def rolling_average(values, window):\n"
    "    return [sum(values[i:i + window]) / window\n"
    "            for i in range(len(values) - window + 1)]\n"
)
EXPECTED = {
    "clean_pass": {"layered_v1": ("verified", 6), "layered_stop_v1": ("verified", 5)},
    "generated_conflict": {
        "layered_v1": ("needs_review", 5),
        "layered_stop_v1": ("needs_review", 3),
    },
    "visible_only": {"layered_v1": ("failed", 3), "layered_stop_v1": ("failed", 2)},
    "late_mutation": {"layered_v1": ("failed", 3), "layered_stop_v1": ("verified", 2)},
}


class Scenario:
    model = "scripted-stopping-validation-not-a-model"

    def __init__(self, name):
        self.name, self.calls = name, 0

    def complete(self, messages, tools, max_tokens):
        turn = self.calls
        self.calls += 1
        if "class IndependentTests" in json.dumps(messages):
            raise AssertionError("independent assertions exposed")
        case = get_case("rolling_average")
        if self.name == "clean_pass":
            return ReplayProvider(case).complete(messages, tools, max_tokens)
        edit = case["replay_edits"][0]
        if self.name == "generated_conflict":
            steps = [
                [("replace_text", edit)],
                [("write_test", {"path": "tests/test_agent_wrong.py", "content": BAD_TEST})],
                [("run_tests", {})],
                [("read_file", {"path": "README.md"})],
            ]
        elif self.name == "visible_only":
            steps = [[("replace_text", {**edit, "new": INCOMPLETE})], [("run_tests", {})]]
        else:
            steps = [
                [("replace_text", edit)],
                [
                    ("run_tests", {}),
                    (
                        "replace_text",
                        {"path": edit["path"], "old": edit["new"], "new": edit["old"]},
                    ),
                ],
            ]
        calls = [
            {
                "id": f"scenario_{turn}_{i}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for i, (name, args) in enumerate(steps[turn] if turn < len(steps) else [])
        ]
        return {
            "message": {
                "role": "assistant",
                "content": "固定合成轨迹，非模型。",
                "tool_calls": calls,
            },
            "usage": {},
        }


class RecordingEngine(AgentEngine):
    def __init__(self, settings, store):
        super().__init__(settings, store)
        self.executions = []

    def _test_runner(self, state):
        runner = super()._test_runner(state)

        def recorded(*args, **kwargs):
            result = runner(*args, **kwargs)
            self.executions.append({"run_id": state.run_id, **result})
            return result

        return recorded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    output = args.out.resolve()
    runs_path = output.with_name(output.stem + "-runs.json")
    protocol_path = output.with_name(output.stem + "-protocol.json")
    evidence = output.parent / "evidence" / output.stem
    paths = [output, runs_path, runs_path.with_suffix(".md"), protocol_path, evidence]
    if output.suffix != ".json" or any(path.exists() for path in paths):
        parser.error("use new JSON output, protocol, runs, and evidence paths")
    probe = DockerRunner().preflight()
    if not probe["available"]:
        parser.error("Docker unavailable; no local fallback")
    root = Path(__file__).resolve().parents[1]
    settings = Settings(data_dir=root / "work" / "stopping-validation" / uuid.uuid4().hex)
    store = RunStore(settings.data_dir / "runs")
    protocol = {
        "schema_version": "repofix.stopping-engineering.v1",
        "created_at": utc_now(),
        "code_sha256": code_fingerprint(),
        "script_sha256": sha256(Path(__file__).read_bytes()),
        "case_sha256": case_fingerprint(get_case("rolling_average")),
        "execution_image": probe["image_id"],
        "limits": Limits().model_dump(),
        "expected_status_and_provider_calls": EXPECTED,
        "provider": "replay",
        "model_calls": 0,
        "notice": "Scripted development regressions only; no model cost or quality estimate.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    protocol_bytes = (json.dumps(protocol, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    protocol_path.write_bytes(protocol_bytes)
    engine, states, checks = RecordingEngine(settings, store), [], []
    for index, (name, policies) in enumerate(EXPECTED.items()):
        order = list(policies) if index % 2 == 0 else list(reversed(policies))
        for policy in order:
            status, calls = policies[policy]
            provider = Scenario(name)
            state = create_run(
                store,
                "rolling_average",
                feedback_policy=policy,
                runner_kind="docker",
                runner_image=probe["image_id"],
            )
            result = engine.run(state.run_id, provider)
            states.append(result)
            events = store.events(state.run_id)
            cancelled = [
                c for e in events if e["kind"] == "stopped" for c in e["cancelled_call_ids"]
            ]
            valid = (
                result.status == status
                and result.turns == calls == provider.calls
                and result.grade is not None
                and not result.pending_calls
            )
            if name == "visible_only":
                valid &= bool(
                    result.final_public
                    and result.final_public["passed"]
                    and not result.grade["passed"]
                )
            if name == "generated_conflict":
                path = store.directory(state.run_id) / "repository/tests/test_agent_wrong.py"
                valid &= path.read_text("utf-8") == BAD_TEST
            if name == "late_mutation" and policy == "layered_stop_v1":
                valid &= cancelled == ["scenario_1_1"]
            Workspace(store.directory(state.run_id)).verify_integrity(state.manifest)
            check = {
                "scenario": name,
                "feedback_policy": policy,
                "run_id": result.run_id,
                "expected_status": status,
                "actual_status": result.status,
                "expected_provider_calls": calls,
                "actual_provider_calls": provider.calls,
                "stop_reason": result.stop_reason,
                "cancelled_call_ids": cancelled,
                "passed": bool(valid),
            }
            checks.append(check)
            print(json.dumps(check), flush=True)
    write_report(states, runs_path)
    exported = export(runs_path, evidence, store.root)
    verified_files = verify(evidence / "MANIFEST.json", runs_path)
    cleanup = bool(engine.executions) and all(
        item.get("cleanup_verified")
        and item.get("container_name")
        and item.get("image_id") == probe["image_id"]
        for item in engine.executions
    )
    unchanged = (
        protocol_path.read_bytes() == protocol_bytes
        and code_fingerprint() == protocol["code_sha256"]
        and sha256(Path(__file__).read_bytes()) == protocol["script_sha256"]
        and case_fingerprint(get_case("rolling_average")) == protocol["case_sha256"]
    )
    report = {
        **protocol,
        "protocol_sha256": sha256(protocol_bytes),
        "protocol_path": str(protocol_path),
        "checks": checks,
        "execution_count": len(engine.executions),
        "executions": engine.executions,
        "cleanup_verified": cleanup,
        "frozen_inputs_unchanged": unchanged,
        "runs_report": str(runs_path),
        "run_root": str(store.root),
        "evidence": exported,
        "verified_files": verified_files,
        "real_model_calls": 0,
        "real_model_token_savings": None,
        "passed": all(item["passed"] for item in checks) and cleanup and unchanged,
    }
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "report": str(output),
                "containers": len(engine.executions),
                "verified_files": verified_files,
            }
        )
    )
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
