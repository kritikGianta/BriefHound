// Live view of the agent's LangGraph run, drawn on the hand-built SVG in app.html.
//
// The server sends one "step" event per finished graph node (named exactly as in graph.py) and an
// "interrupt" event, with a kind, when the graph pauses. This module turns that stream into node
// states: done, active (the node most likely running now) and waiting (paused for the user), and
// marks each edge the run actually took. Nothing here affects the run; it only draws it.

import { $, $$ } from "./core.js";

// The successor to show as "running" after a node finishes. Conditional edges use the common path
// and are corrected as soon as the next event arrives.
const NEXT = {
  __start__: "recall",
  recall: "intake",
  intake: "plan",
  clarify: "intake",
  review_plan: "fetch",
  fetch: "compute_metrics",
  compute_metrics: "analyze_batch",
  merge_skills: "write_brief",
  write_brief: "remember",
  remember: "__end__",
};
const PAUSE_NODE = { clarify: "clarify", plan_review: "review_plan" };
const MAX_DRAWN_BATCHES = 3;

// Run-log node labels (RunEvent.node) mapped to graph nodes, used to redraw a run after a reload.
const LOG_NODE = { recall: "recall", intake: "intake", clarify: "clarify", plan: "plan", review_plan: "review_plan", fetch: "fetch", brief: "write_brief", remember: "remember" };
// Nodes that can log several lines per visit: only this line marks the visit.
const VISIT_LINE = { intake: /^Request /, fetch: /^Search \d/, brief: /^Brief ready/ };

export function createGraphView(svg, statusLine) {
  if (!svg) return null;
  const node = (name) => $(`[data-node="${name}"]`, svg);
  const edges = (from, to) => $$(`[data-edge="${from}>${to}"]`, svg);
  let last = "__start__";
  let visits = {};
  let batches = { expected: 0, done: 0 };
  let reviewWanted = false;

  function setStatus(text) {
    if (statusLine) statusLine.textContent = text;
  }

  function clearActive() {
    $$(".gn.is-active, .gn-batch.is-active", svg).forEach((n) => n.classList.remove("is-active"));
  }

  function activate(name) {
    clearActive();
    if (!name) return;
    if (name === "analyze_batch") {
      const count = Math.max(1, Math.min(batches.expected || 1, MAX_DRAWN_BATCHES));
      $$(".gn-batch", svg).forEach((b, i) => b.classList.toggle("is-active", i < count && !b.classList.contains("is-done")));
      return;
    }
    node(name)?.classList.add("is-active");
  }

  function count(name) {
    visits[name] = (visits[name] || 0) + 1;
    const label = node(name)?.querySelector(".gn-count");
    if (label) label.textContent = visits[name] > 1 ? `×${visits[name]}` : "";
  }

  function take(from, to) {
    for (const edge of edges(from, to)) {
      const index = edge.dataset.batch;
      if (index !== undefined && Number(index) >= Math.max(1, Math.min(batches.done || batches.expected, MAX_DRAWN_BATCHES))) continue;
      edge.hidden = false;
      edge.classList.add("is-taken");
    }
  }

  function reset({ review = false } = {}) {
    reviewWanted = review;
    last = "__start__";
    visits = {};
    batches = { expected: 0, done: 0 };
    $$(".is-done, .is-active, .is-waiting, .is-taken, .is-skipped", svg).forEach((n) => n.classList.remove("is-done", "is-active", "is-waiting", "is-taken", "is-skipped"));
    $$(".gn-count", svg).forEach((n) => (n.textContent = ""));
    $$('[data-edge="compute_metrics>merge_skills"]', svg).forEach((e) => (e.hidden = true));
    node("__start__")?.classList.add("is-done");
  }

  function start({ review = false } = {}) {
    reset({ review });
    activate("recall");
    setStatus("Running…");
  }

  // A graph node finished.
  function step(name) {
    if (!node(name)) return;
    if (name === "analyze_batch") {
      batches.done += 1;
      const drawn = $$(".gn-batch", svg);
      drawn[Math.min(batches.done, MAX_DRAWN_BATCHES) - 1]?.classList.add("is-done");
      drawn[Math.min(batches.done, MAX_DRAWN_BATCHES) - 1]?.classList.remove("is-active");
      take("compute_metrics", "analyze_batch");
      setStatus(`Analysing skills: ${batches.done} of ${batches.expected || batches.done} batches done`);
      if (batches.expected && batches.done >= batches.expected) activate("merge_skills");
      last = "analyze_batch";
      return;
    }
    node(name).classList.remove("is-waiting", "is-active");
    node(name).classList.add("is-done");
    count(name);
    take(last, name);
    if (name === "fetch" && last === "plan" && visits.plan > 1) setStatus(`Broadened search, attempt ${visits.plan}`);
    last = name;
    let next = NEXT[name];
    if (name === "plan") next = reviewWanted && visits.plan === 1 ? "review_plan" : "fetch";
    activate(next);
    if (name === "remember") {
      node("__end__")?.classList.add("is-done");
      take("remember", "__end__");
      clearActive();
      setStatus("Finished. The dark nodes and edges are the path this run took.");
    } else if (name !== "analyze_batch") {
      setStatus(`Last step: ${name}`);
    }
  }

  // Progress text carries the batch count before the batches finish.
  function progress(event) {
    const match = /in (\d+) parallel batch/.exec(event.message || "");
    if (match) {
      batches.expected = Number(match[1]);
      if (last === "compute_metrics") activate("analyze_batch");
    }
  }

  function pause(kind) {
    const name = PAUSE_NODE[kind] || "clarify";
    clearActive();
    take(last, name);
    node(name)?.classList.add("is-waiting");
    setStatus(kind === "plan_review" ? "Paused: waiting for you to approve the plan" : "Paused: waiting for your answers");
  }

  function resumed(kind) {
    const name = PAUSE_NODE[kind] || "clarify";
    node(name)?.classList.remove("is-waiting");
    node(name)?.classList.add("is-active");
    setStatus("Resuming…");
  }

  function failed() {
    clearActive();
    setStatus("The run stopped with an error.");
  }

  // Redraw a run from its saved log (after a page reload). Coarser than live events, but faithful.
  function replay(log, { waitingKind, review = false } = {}) {
    reset({ review });
    for (const event of log || []) {
      if (event.node === "analyze") {
        progress(event);
        if (!visits.compute_metrics) step("compute_metrics");
        if (/^Batch \d+/.test(event.message || "")) step("analyze_batch");
        if (/^Skills mentioned/.test(event.message || "")) step("merge_skills");
        continue;
      }
      const name = LOG_NODE[event.node];
      const marker = VISIT_LINE[event.node];
      if (name && (!marker || marker.test(event.message || ""))) step(name);
    }
    if (waitingKind) pause(waitingKind);
  }

  reset();
  return { start, step, progress, pause, resumed, failed, replay, reset };
}
