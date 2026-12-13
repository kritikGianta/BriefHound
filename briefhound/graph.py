"""StateGraph wiring.

START -> recall -> intake -- clear --> plan -> fetch -- enough postings --> compute_metrics
                     |  ^                ^        |
             unclear |  | answer         |  too few (max 2 retries)
                     v  |                +--------+
                   clarify (interrupt)

compute_metrics -- Send per batch --> analyze_batch (parallel) -> merge_skills
                -> write_brief -> remember -> END
"""

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from briefhound.nodes import AgentDeps, AgentNodes
from briefhound.state import AgentState


def build_graph(deps: AgentDeps, checkpointer=None, store=None) -> CompiledStateGraph:
    nodes = AgentNodes(deps)
    graph = StateGraph(AgentState)

    graph.add_node("recall", nodes.recall)
    graph.add_node("intake", nodes.intake)
    graph.add_node("clarify", nodes.clarify)
    graph.add_node("plan", nodes.plan)
    graph.add_node("fetch", nodes.fetch)
    graph.add_node("compute_metrics", nodes.compute_metrics)
    graph.add_node("analyze_batch", nodes.analyze_batch)
    graph.add_node("merge_skills", nodes.merge_skills)
    graph.add_node("write_brief", nodes.write_brief)
    graph.add_node("remember", nodes.remember)

    graph.add_edge(START, "recall")
    graph.add_edge("recall", "intake")
    # Decision 1: is the request clear enough to search, or do we pause and ask?
    graph.add_conditional_edges(
        "intake", nodes.route_after_intake, {"clarify": "clarify", "plan": "plan"}
    )
    graph.add_edge("clarify", "intake")
    graph.add_edge("plan", "fetch")
    # Decision 2: enough relevant postings, or broaden and fetch again (bounded retries)?
    graph.add_conditional_edges(
        "fetch", nodes.route_after_fetch, {"plan": "plan", "compute_metrics": "compute_metrics"}
    )
    # Map-reduce: one analyze_batch per batch of postings via the Send API.
    graph.add_conditional_edges("compute_metrics", nodes.fan_out, ["analyze_batch", "merge_skills"])
    graph.add_edge("analyze_batch", "merge_skills")
    graph.add_edge("merge_skills", "write_brief")
    graph.add_edge("write_brief", "remember")
    graph.add_edge("remember", END)

    return graph.compile(checkpointer=checkpointer, store=store, name="briefhound")
