import pytest

from briefhound.runner import AgentRunner
from tests.fakes import FakeProvider, make_posting


def _graph(make_graph):
    provider = FakeProvider(
        postings_for=lambda q, p: [make_posting(i, q.title) for i in range(20)] if p == 1 else []
    )
    graph, _ = make_graph(providers=[provider])
    return AgentRunner(graph)


def test_clear_run_emits_progress_then_complete(make_graph):
    runner = _graph(make_graph)
    thread_id, events = runner.start("Data Analyst, Bangalore", "u1")
    events = list(events)
    types = [e["type"] for e in events]
    assert types[0] == "started" and types[-1] == "complete"
    assert "progress" in types and "interrupt" not in types
    nodes = {e["node"] for e in events if e["type"] == "progress"}
    assert {"intake", "plan", "fetch", "analyze", "brief"} <= nodes
    assert events[-1]["brief"]["role"] == "Data Analyst"
    assert runner.snapshot(thread_id, "u1")["status"] == "complete"
    steps = [e["node"] for e in events if e["type"] == "step"]
    assert steps[0] == "recall" and steps[-1] == "remember"
    assert set(steps) <= set(runner.graph.get_graph().nodes)


def test_interrupt_then_resume(make_graph):
    runner = _graph(make_graph)
    thread_id, events = runner.start("Engineer, Texas", "u1")
    events = list(events)
    assert events[-1]["type"] == "interrupt"
    assert events[-1]["kind"] == "clarify"
    assert events[-1]["questions"]
    snapshot = runner.snapshot(thread_id, "u1")
    assert snapshot["status"] == "awaiting_input"
    assert snapshot["interrupt"]["questions"] == events[-1]["questions"]

    resumed = list(runner.resume(thread_id, "Software engineer, Austin", "u1"))
    assert resumed[-1]["type"] == "complete"


def test_resume_rejected_when_not_waiting(make_graph):
    runner = _graph(make_graph)
    with pytest.raises(ValueError):
        list(runner.resume("missing-thread", "x"))


def test_unknown_thread_snapshot(make_graph):
    assert _graph(make_graph).snapshot("nope")["status"] == "not_found"


def test_unexpected_errors_become_error_events(make_graph):
    class Boom:
        def stream(self, *a, **k):
            raise RuntimeError("kaput")

    runner = AgentRunner(Boom())
    _, events = runner.start("Data Analyst, Bangalore")
    events = list(events)
    assert events[-1]["type"] == "error"
    assert "kaput" not in events[-1]["message"]


def test_plan_review_round_trip(make_graph):
    runner = _graph(make_graph)
    thread_id, events = runner.start("Data Analyst, Bangalore", "u1", review_plan=True)
    pause = list(events)[-1]
    assert pause["type"] == "interrupt" and pause["kind"] == "plan_review"
    snapshot = runner.snapshot(thread_id, "u1")
    assert snapshot["next"] == ["review_plan"]
    resumed = list(runner.resume(thread_id, {"approve": True}, "u1"))
    assert resumed[-1]["type"] == "complete"
    assert resumed[-1]["brief"]["run_notes"]["plan_review"]["approved_as_proposed"] is True
