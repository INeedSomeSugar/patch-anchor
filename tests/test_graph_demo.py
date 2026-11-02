import pytest

from repofix.engine import AgentEngine, create_run
from repofix.graph_demo import run_graph
from repofix.schema import Limits

pytest.importorskip("langgraph")


def test_graph_preserves_budget_and_terminal_runs(settings, store):
    run = create_run(store, "csv_records", limits=Limits(max_turns=2))
    engine = AgentEngine(settings, store)
    result = run_graph(engine, run.run_id)
    saved = store.load(run.run_id)
    assert result["status"] == saved.status == "budget_exhausted"
    assert saved.turns == 2 and saved.error_code == "turn_limit"

    class MustNotCall:
        model = "unused"

        def complete(self, *args):
            raise AssertionError("terminal run must not call provider")

    again = run_graph(engine, run.run_id, provider=MustNotCall())
    assert again["nodes"] == 0 and again["status"] == "budget_exhausted"


def test_graph_continues_existing_pause_and_preserves_stop(settings, store):
    run = create_run(store, "csv_records", feedback_policy="layered_stop_v1")
    engine = AgentEngine(settings, store)
    paused = engine.run(run.run_id, pause_after_turns=2)
    assert paused.status == "paused" and paused.turns == 2
    result = run_graph(engine, run.run_id)
    saved = store.load(run.run_id)
    assert result["status"] == "verified"
    assert saved.turns == 5 and saved.stop_reason == "trusted_tests_passed"
    assert saved.grade["passed"] and not saved.pending_calls
