from __future__ import annotations

import json
from importlib.metadata import version
from pathlib import Path

from .cases import dataset_type
from .config import Settings
from .engine import AgentEngine, public_state
from .schema import RunState
from .storage import RunStore, sha256, utc_now


def code_fingerprint() -> str:
    directory = Path(__file__).parent
    manifest = {p.name: sha256(p.read_bytes()) for p in sorted(directory.glob("*.py"))}
    return sha256(json.dumps(manifest, sort_keys=True).encode())


class _InjectedInterruption(BaseException):
    """Stop the evaluator at a committed tool result before graph acknowledgement."""


class _RecoveryProbeStore(RunStore):
    fired = False

    def save(self, state: RunState) -> None:
        super().save(state)
        if not self.fired and state.status == "running" and state.tool_calls:
            self.fired = True
            raise _InjectedInterruption()


def probe_recovery(settings: Settings, store: RunStore, run_id: str) -> tuple[RunState, bool]:
    if store.load(run_id).provider != "replay":
        raise ValueError("the recovery probe requires the replay provider")
    try:
        result = AgentEngine(settings, _RecoveryProbeStore(store.root)).run(run_id)
    except _InjectedInterruption:
        return AgentEngine(settings, RunStore(store.root)).run(run_id), True
    return result, False


def _budget_observation(state: RunState, row: dict) -> dict[str, bool | None]:
    limits = state.limits
    return {
        "turns": state.turns <= limits.max_turns,
        "tool_calls": state.tool_calls <= limits.max_tool_calls,
        "provider_attempts": (
            state.provider_attempts <= limits.max_turns
            if state.provider_attempts is not None
            else None
        ),
        "observed_tokens": (
            state.observed_tokens <= limits.max_observed_tokens
            if row["token_accounting_complete"]
            else None
        ),
        "elapsed_seconds": state.elapsed_seconds <= limits.max_seconds,
        "final_context_chars": (
            len(json.dumps(state.messages, ensure_ascii=False)) <= limits.max_context_chars
        ),
    }


def _report_groups(rows: list[dict]) -> list[dict]:
    by_config: dict[tuple, list[dict]] = {}
    configuration = (
        "agent",
        "provider",
        "model",
        "strategy",
        "feedback_policy",
        "runner_kind",
        "runner_image",
        "execution_image_id",
    )
    for row in rows:
        key = tuple(row[k] for k in configuration) + (tuple(row["limits"].items()),)
        by_config.setdefault(key, []).append(row)

    groups = []
    for group in by_config.values():
        first = group[0]
        real = first["provider"] == "deepseek"
        attempted = len(group)
        verified = sum(row["status"] == "verified" for row in group)
        public_passed = sum(bool((row["final_public"] or {}).get("passed")) for row in group)
        independent_passed = sum(bool((row["grade"] or {}).get("passed")) for row in group)
        recoveries = [row for row in group if row.get("recovery_injected")]
        recovered = sum(row["status"] == "verified" for row in recoveries)
        groups.append(
            {
                **{key: first[key] for key in configuration},
                "limits": first["limits"],
                "needs_review": sum(row["status"] == "needs_review" for row in group),
                "stalled": sum(row["status"] == "stalled" for row in group),
                "attempted": attempted,
                "verified": verified,
                "errors": sum(row["status"] == "error" for row in group),
                "recovery_uncertain": sum(row["status"] == "recovery_uncertain" for row in group),
                "budget_exhausted": sum(row["status"] == "budget_exhausted" for row in group),
                "real_model_repair_rate": verified / attempted if real else None,
                "replay_pipeline_pass_rate": verified / attempted if not real else None,
                "public_test_pass_rate": public_passed / attempted,
                "independent_test_pass_rate": independent_passed / attempted,
                "observed_tokens": sum(row["observed_tokens"] for row in group) if real else None,
                "token_accounting_complete": real
                and all(row["token_accounting_complete"] for row in group),
                "model_calls": _complete_sum(group, "model_calls"),
                "provider_attempts": _complete_sum(group, "provider_attempts"),
                "tool_calls": sum(row["tool_calls"] for row in group),
                "elapsed_seconds": round(sum(row["elapsed_seconds"] for row in group), 3),
                "recovery_attempted": len(recoveries),
                "recovery_verified": recovered,
                "fault_recovery_success_rate": recovered / len(recoveries) if recoveries else None,
                "duplicate_tool_attempts": _complete_sum(group, "duplicate_tool_attempts"),
                "reused_tool_results": sum(row["reused_tool_results"] for row in group),
                "budget_compliance": {
                    key: {
                        "observed": sum(row["budget"][key] is not None for row in group),
                        "within": sum(row["budget"][key] is True for row in group),
                    }
                    for key in first["budget"]
                },
            }
        )
    return groups


def _complete_sum(rows: list[dict], key: str) -> int | None:
    values = [row[key] for row in rows]
    return sum(values) if all(value is not None for value in values) else None


def validate_output(destination: Path) -> None:
    if (
        destination.suffix != ".json"
        or destination.exists()
        or destination.with_suffix(".md").exists()
    ):
        raise ValueError("report already exists or is not a new .json path")


def write_report(
    states: list[RunState], destination: Path, *, recovery_probes: dict[str, bool] | None = None
) -> dict:
    validate_output(destination)
    rows = []
    for state in states:
        row = public_state(state)
        row["budget"] = _budget_observation(state, row)
        if recovery_probes is not None:
            row["recovery_injected"] = recovery_probes[state.run_id]
        rows.append(row)
    report = {
        "created_at": utc_now(),
        "code_sha256": code_fingerprint(),
        "framework_versions": {
            package: version(package)
            for package in (
                "langchain",
                "langchain-core",
                "langgraph",
                "langgraph-checkpoint-sqlite",
            )
        }
        if any(state.agent != "native" for state in states)
        else {},
        "scenario": "interrupt_after_first_tool_result"
        if recovery_probes is not None
        else "normal",
        "dataset_type": dataset_type([state.case_id for state in states]),
        "interpretation": "Small development demonstration; not SWE-bench, not an independent "
        "human-reviewed benchmark, and not a production effectiveness claim.",
        "grouping": "Agent, provider, model, strategy, feedback policy, runner, and limits.",
        "denominator": "All attempted runs, including provider errors and budget exhaustion.",
        "independence": "Grading assertions are outside the model-visible repository; "
        "they are authored by this project, not an external review panel.",
        "groups": _report_groups(rows),
        "runs": rows,
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    lines = [
        "# RepoFix 开发任务评测",
        "",
        f"生成时间：{report['created_at']}",
        f"代码 SHA-256：{report['code_sha256']}",
        "",
        f"任务类型：{report['dataset_type']}。独立评分测试不提供给模型，"
        "但不代表外部专家或公开基准验证。小样本仅展示当前执行情况。",
        "",
        f"场景：{report['scenario']}",
        "",
        "| Agent | 供应商 | 模型 | 策略 | 反馈协议 | 验证通过 | 公开通过率 | 独立通过率 | "
        "已知 token | 模型调用 | 工具结果 | 重复派发 | 恢复通过 | 总耗时 (秒) |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for group in report["groups"]:
        tokens = group["observed_tokens"]
        recovery = f"{group['recovery_verified']}/{group['recovery_attempted']}"
        lines.append(
            f"| {group['agent']} | {group['provider']} | {group['model']} | {group['strategy']} | "
            f"{group['feedback_policy']} | {group['verified']}/{group['attempted']} | "
            f"{group['public_test_pass_rate']:.0%} | {group['independent_test_pass_rate']:.0%} | "
            f"{tokens if tokens is not None else 'N/A'} | {group['model_calls']} | "
            f"{group['tool_calls']} | {group['duplicate_tool_attempts']} | "
            f"{recovery if group['recovery_attempted'] else 'N/A'} | {group['elapsed_seconds']} |"
        )
    lines += [
        "",
        "| 任务 | Agent | 策略 | 状态 | 模型轮数 | 工具次数 | run_id |",
        "|---|---|---|---|---:|---:|---|",
    ]
    for state in states:
        lines.append(
            f"| {state.case_id} | {state.agent} | {state.strategy} | {state.status} | "
            f"{state.turns} | {state.tool_calls} | {state.run_id} |"
        )
    lines += [
        "",
        "评分要求：原始可见测试失败，源码确实改变，最终可见测试与独立测试全部通过。",
        "token 为接口返回的实际用量，缺失时不估算。回放不产生真实模型修复率。",
        "同一工具 ID 的追加派发计为重复，复用已保存结果另计。各项预算检查和恢复标记见 JSON。",
        "",
    ]
    with destination.with_suffix(".md").open("x", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    return report
