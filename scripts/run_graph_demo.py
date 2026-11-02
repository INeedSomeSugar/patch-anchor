"""Run the optional StateGraph with the built-in scripted replay and real tests."""

import argparse
import json
from pathlib import Path

from repofix.config import Settings
from repofix.engine import AgentEngine, create_run
from repofix.graph_demo import run_graph
from repofix.storage import RunStore


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", default="csv_records", choices=["csv_records", "merge_intervals"])
    p.add_argument("--run-dir", type=Path, default=Path("work/langgraph-demo"))
    p.add_argument("--output", type=Path, default=Path("work/langgraph-demo.json"))
    args = p.parse_args()
    if args.output.exists():
        p.error("output must be new")
    store = RunStore(args.run_dir)
    run = create_run(store, args.case, feedback_policy="layered_stop_v1")
    graph = run_graph(AgentEngine(Settings(data_dir=args.run_dir), store), run.run_id)
    state = store.load(run.run_id)
    report = {
        "graph": graph,
        "patch_sha256": state.patch_sha256,
        "turns": state.turns,
        "tool_calls": state.tool_calls,
        "public": state.final_public,
        "independent": state.grade,
        "stop_reason": state.stop_reason,
        "evidence_type": "scripted_replay_real_tests",
        "paid_api_calls": 0,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"status": state.status, "report": str(args.output)}))
    if state.status != "verified":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
