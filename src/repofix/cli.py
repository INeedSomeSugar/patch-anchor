from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
from typing import get_args

from pydantic import ValidationError

from .cases import all_cases, get_case, public_case
from .config import Settings
from .engine import AgentEngine, create_run, public_state
from .evaluation import probe_recovery, validate_output, write_report
from .providers import DeepSeekProvider, ProviderError
from .schema import AgentKind, FeedbackPolicy, Limits
from .storage import RunStore


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _stream_update(node: str) -> None:
    print(json.dumps({"node": node}), file=sys.stderr, flush=True)


def _check_frameworks(parser, agents) -> None:
    if set(agents) - {"native"} and any(
        find_spec(name) is None
        for name in ("langchain", "langgraph", "langgraph.checkpoint.sqlite")
    ):
        parser.error("install RepoFix with the [frameworks] extra")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="RepoFix execution-feedback coding agent")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="list trusted fixed development tasks")
    listing.add_argument("--include-upstream", action="store_true")
    listing.add_argument("--include-holdout", action="store_true")
    sub.add_parser("doctor", help="check DeepSeek model catalog without revealing credentials")
    runner_check = sub.add_parser(
        "runner-check", help="check Docker readiness without pulling images"
    )
    runner_check.add_argument("--image", default="python:3.12-slim")
    serve = sub.add_parser("serve", help="open a loopback-only demo service")
    serve.add_argument("--port", type=int, default=int(os.environ.get("REPOFIX_PORT", "8011")))
    run = sub.add_parser("run")
    run.add_argument("--case", required=True)
    run.add_argument("--provider", choices=["replay", "deepseek"], default="replay")
    run.add_argument("--agent", choices=get_args(AgentKind), default="native")
    run.add_argument("--stream", action="store_true", help="stream framework steps to stderr")
    run.add_argument("--strategy", choices=["feedback", "single_patch"], default="feedback")
    run.add_argument("--pause-after-turns", type=int, default=0)
    resume = sub.add_parser("resume")
    resume.add_argument("run_id")
    resume.add_argument("--stream", action="store_true", help="stream framework steps to stderr")
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--provider", choices=["replay", "deepseek"], default="replay")
    evaluate.add_argument("--agents", nargs="+", choices=get_args(AgentKind), default=["native"])
    evaluate.add_argument(
        "--recovery-probe",
        action="store_true",
        help="interrupt after the first saved tool result, then resume (replay only)",
    )
    evaluate.add_argument("--cases", nargs="+", default=[case["id"] for case in all_cases()])
    evaluate.add_argument(
        "--strategies", nargs="+", choices=["feedback", "single_patch"], default=["feedback"]
    )
    evaluate.add_argument("--out", type=Path)
    for command in (run, evaluate):
        command.add_argument("--runner", choices=["local", "docker"], default="local")
        command.add_argument("--image", default="python:3.12-slim")
        for name, field in Limits.model_fields.items():
            command.add_argument("--" + name.replace("_", "-"), type=int, default=field.default)
    experiment = sub.add_parser("experiment", help="freeze and resume repeat development trials")
    experiment.add_argument("action", choices=["create", "run", "status", "export"])
    experiment.add_argument("--id")
    experiment.add_argument("--provider", choices=["replay", "deepseek"], default="deepseek")
    experiment.add_argument("--cases", nargs="+", default=[case["id"] for case in all_cases()])
    experiment.add_argument("--strategies", nargs="+", default=["feedback", "single_patch"])
    experiment.add_argument("--repeats", type=int, default=2)
    experiment.add_argument("--out", type=Path)
    experiment.add_argument("--runner", choices=["local", "docker"], default="local")
    for command in (run, evaluate, experiment):
        command.add_argument(
            "--feedback-policy", choices=get_args(FeedbackPolicy), default="layered_v1"
        )
    args = parser.parse_args(argv)
    if args.command in {"run", "evaluate"}:
        try:
            limits = Limits(**{name: getattr(args, name) for name in Limits.model_fields})
        except ValidationError as exc:
            parser.error(str(exc))
    if args.command == "runner-check":
        from .docker_runner import DockerRunner

        result = DockerRunner(args.image).preflight()
        emit(result)
        return 0 if result["available"] else 1
    if args.command == "list":
        emit(
            [
                public_case(case)
                for case in all_cases(
                    include_upstream=args.include_upstream, include_holdout=args.include_holdout
                )
            ]
        )
        return 0
    settings = Settings.from_env()
    if args.command == "experiment":
        from .experiments import Experiments

        experiments = Experiments(settings)
        if args.action == "create":
            model = "scripted-replay-not-a-model"
            if args.provider == "deepseek":
                provider = DeepSeekProvider(settings)
                try:
                    provider.discover()
                    model = provider.model
                finally:
                    provider.close()
            result = experiments.create(
                args.cases,
                args.strategies,
                args.repeats,
                args.provider,
                model,
                args.runner,
                feedback_policy=args.feedback_policy,
            )
            emit(
                {
                    "experiment_id": result["experiment_id"],
                    "manifest_sha256": result["manifest_sha256"],
                    "trial_count": len(result["trials"]),
                }
            )
        else:
            if not args.id:
                parser.error("experiment requires --id")
            if args.action == "run":
                result = experiments.run(args.id)
            elif args.action == "export":
                if not args.out:
                    parser.error("experiment export requires --out")
                result = experiments.export(args.id, args.out)
            else:
                result = experiments.summary(args.id)
            emit({key: value for key, value in result.items() if key != "trials"})
        return 0
    if args.command == "doctor":
        provider = None
        try:
            provider = DeepSeekProvider(settings)
            models = provider.discover()
            emit(
                {
                    "provider": "deepseek",
                    "credential_present": True,
                    "catalog_verified": True,
                    "selected_model": provider.model,
                    "available_models": models,
                }
            )
            return 0
        except ProviderError as exc:
            emit({"provider": "deepseek", "error": str(exc)})
            return 1
        finally:
            if provider:
                provider.close()
    if args.command == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port, log_level="warning")
        return 0
    store = RunStore(settings.data_dir / "runs")
    engine = AgentEngine(settings, store)
    if args.command == "run":
        _check_frameworks(parser, [args.agent])
        if args.stream and args.agent == "native":
            parser.error("--stream requires --agent langchain or langgraph")
        if args.pause_after_turns < 0:
            parser.error("--pause-after-turns must be nonnegative")
        state = create_run(
            store,
            args.case,
            args.provider,
            args.strategy,
            limits,
            runner_kind=args.runner,
            runner_image=args.image,
            feedback_policy=args.feedback_policy,
            agent=args.agent,
        )
        result = engine.run(
            state.run_id,
            pause_after_turns=args.pause_after_turns,
            on_update=_stream_update if args.stream else None,
        )
        emit(public_state(result))
        return 0 if result.status in {"verified", "paused"} else 1
    if args.command == "resume":
        agent = store.load(args.run_id).agent
        _check_frameworks(parser, [agent])
        if args.stream and agent == "native":
            parser.error("--stream requires a langchain or langgraph run")
        result = engine.run(args.run_id, on_update=_stream_update if args.stream else None)
        emit(public_state(result))
        return 0 if result.status == "verified" else 1
    _check_frameworks(parser, args.agents)
    destination = args.out or Path("reports") / (
        "evaluation-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
    )
    try:
        validate_output(destination)
        for case_id in args.cases:
            if isinstance(get_case(case_id)["provenance"], dict) and args.runner != "docker":
                raise ValueError("managed_fixtures_require_docker_runner")
        if args.recovery_probe and args.provider != "replay":
            raise ValueError("--recovery-probe requires --provider replay")
    except ValueError as exc:
        parser.error(str(exc))
    image = args.image
    if args.runner == "docker":
        from .docker_runner import DockerRunner

        docker = DockerRunner(image).preflight()
        if not docker["available"]:
            emit({"error": docker["reason"]})
            return 1
        image = docker["image_id"]
    if args.provider == "deepseek":
        provider = None
        try:
            provider = DeepSeekProvider(settings)
            provider.discover()
            settings = replace(settings, model=provider.model)
        except ProviderError as exc:
            emit({"provider": "deepseek", "error": str(exc)})
            return 1
        finally:
            if provider is not None:
                provider.close()
        engine = AgentEngine(settings, store)
    states = []
    recovery_probes = {} if args.recovery_probe else None
    for case_id in args.cases:
        for strategy in args.strategies:
            for agent in args.agents:
                state = create_run(
                    store,
                    case_id,
                    args.provider,
                    strategy,
                    limits,
                    runner_kind=args.runner,
                    runner_image=image,
                    feedback_policy=args.feedback_policy,
                    agent=agent,
                )
                if recovery_probes is None:
                    state = engine.run(state.run_id)
                else:
                    state, injected = probe_recovery(settings, store, state.run_id)
                    recovery_probes[state.run_id] = injected
                states.append(state)
                emit(
                    {
                        "run_id": state.run_id,
                        "case_id": case_id,
                        "strategy": strategy,
                        "agent": agent,
                        "status": state.status,
                        "error_code": state.error_code,
                    }
                )
    report = write_report(states, destination, recovery_probes=recovery_probes)
    emit({"report": str(destination.resolve()), "groups": report["groups"]})
    return 0 if all(state.status == "verified" for state in states) else 1


if __name__ == "__main__":
    raise SystemExit(main())
