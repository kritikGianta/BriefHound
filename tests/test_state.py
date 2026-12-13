import sqlite3
import warnings

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from briefhound.schemas import ClarificationRound, HiringRequest, RunEvent
from briefhound.state import AgentState, checkpoint_serde, clarify_rounds, search_retries


def _graph(conn):
    def node(state: AgentState) -> AgentState:
        return {
            "request": HiringRequest(role="Data Analyst", country_code="in"),
            "clarifications": [ClarificationRound(questions=["Which city?"], answer="Bangalore")],
            "run_log": [RunEvent(node="node", message="ran")],
        }

    g = StateGraph(AgentState)
    g.add_node("node", node)
    g.add_edge(START, "node")
    g.add_edge("node", END)
    return g.compile(checkpointer=SqliteSaver(conn, serde=checkpoint_serde()))


def test_pydantic_state_round_trips_through_sqlite_without_warnings(tmp_path):
    db = tmp_path / "cp.sqlite"
    cfg = {"configurable": {"thread_id": "t"}}
    _graph(sqlite3.connect(db, check_same_thread=False)).invoke({"request_text": "x"}, cfg)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        reopened = _graph(sqlite3.connect(db, check_same_thread=False))
        values = reopened.get_state(cfg).values
    assert not [w for w in caught if "unregistered type" in str(w.message)]
    assert isinstance(values["request"], HiringRequest)
    assert values["clarifications"][0].answer == "Bangalore"
    assert clarify_rounds(values) == 1


def test_derived_counters():
    assert clarify_rounds({}) == 0
    assert search_retries({}) == 0
    assert search_retries({"search_attempts": [1, 2, 3]}) == 2
