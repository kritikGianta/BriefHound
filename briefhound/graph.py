"""StateGraph wiring.

START -> recall -> intake -- clear --> plan -- review asked, first plan --> review_plan (interrupt)
                     |  ^                ^   |                                  |
             unclear |  | answer         |   +--------- otherwise ---------+    | approved / edited
                     v  |                |                                 v    v
                   clarify (interrupt)   +------ too few (max 2 retries) -- fetch
                                                                             |
                                                              enough postings v
compute_metrics -- Send per batch --> analyze_batch (parallel) -> merge_skills
                -> write_brief -> remember -> END

plan also goes straight to compute_metrics when a retry would only repeat an earlier search.

frontend/app.html draws this graph by hand; tests/test_web.py checks it has the same nodes and
edges.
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
    graph.add_node("review_plan", nodes.review_plan)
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
    # Optional pause: the user approves or edits the first search plan before any API call.
    graph.add_conditional_edges(
        "plan",
        nodes.route_after_plan,
        {"review_plan": "review_plan", "fetch": "fetch", "compute_metrics": "compute_metrics"},
    )
    graph.add_edge("review_plan", "fetch")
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
