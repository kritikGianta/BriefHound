// BriefHound briefs page: this browser's search history, the saved samples, and the selected brief.
// Routes: /briefs#run=<thread id> and /briefs#sample=<name>. With no hash, the newest finished
// search opens. Plain ES module, no build step.

import { $, $$, briefTitle, el, fmt, getJSON, ID_PATTERN, loadHealth, relativeDate, RUN_KEY, toast, USER } from "./core.js";
import { initBriefView, loadConfig, renderBrief } from "./brief.js";
import { briefIn, historyIn, initBriefsMotion } from "./motion.js";

const STATUS = {
  complete: { label: "", cls: "" },
  awaiting_input: { label: "Needs your answer", cls: "is-waiting" },
  running: { label: "In progress", cls: "is-running" },
  incomplete: { label: "Didn't finish", cls: "is-failed" },
};

let runs = [];
let samples = [];

function parseHash() {
  const match = /^#(run|sample)=(.+)$/.exec(location.hash);
  if (!match) return null;
  const id = decodeURIComponent(match[2]);
  return ID_PATTERN.test(id) ? { kind: match[1], id } : null;
}

function markSelected(selection) {
  $$(".history__item").forEach((item) => {
    const on = Boolean(selection) && item.dataset.kind === selection.kind && item.dataset.id === selection.id;
    item.classList.toggle("is-selected", on);
    if (on) item.setAttribute("aria-current", "true");
    else item.removeAttribute("aria-current");
  });
}

function historyItem({ kind, id, title, meta, status, href }) {
  const s = STATUS[status] || STATUS.complete;
  const body = [
    el("span", { class: "history__name", text: title }),
    el("span", { class: "history__meta" }, s.label ? el("span", { class: `history__status ${s.cls}`, text: s.label }) : null, meta),
  ];
  const node = href
    ? el("a", { class: "history__item", href, "data-kind": kind, "data-id": id }, body)
    : el("div", { class: "history__item is-disabled", "data-kind": kind, "data-id": id, title: "This run stopped before a brief was written." }, body);
  return el("li", {}, node);
}

function runHref(run) {
  if (run.status === "complete") return `/briefs#run=${encodeURIComponent(run.thread_id)}`;
  if (run.status === "awaiting_input" || run.status === "running") return `/app#resume=${encodeURIComponent(run.thread_id)}`;
  return null;
}

function renderHistory() {
  const list = $("#history-list");
  if (!runs.length) {
    list.replaceChildren(el("li", { class: "history__empty", text: "No searches yet in this browser." }));
    return;
  }
  list.replaceChildren(
    ...runs.map((run) =>
      historyItem({
        kind: "run",
        id: run.thread_id,
        title: briefTitle(run.role, run.location) || run.request || "Untitled search",
        meta: [run.postings !== null && run.postings !== undefined ? `${fmt(run.postings)} postings` : null, run.hiring_outlook, relativeDate(run.updated_at)]
          .filter(Boolean)
          .join(" · "),
        status: run.status,
        href: runHref(run),
      }),
    ),
  );
}

function renderSamples() {
  $("#sample-list").replaceChildren(
    ...samples.map((s) =>
      historyItem({
        kind: "sample",
        id: s.name,
        title: briefTitle(s.role, s.location),
        meta: [`${fmt(s.postings)} postings`, s.hiring_outlook].filter(Boolean).join(" · "),
        status: "complete",
        href: `/briefs#sample=${encodeURIComponent(s.name)}`,
      }),
    ),
  );
}

function showEmpty(title, text) {
  $("#brief").hidden = true;
  $("#brief-loading").hidden = true;
  $("#empty-title").textContent = title;
  $("#empty-text").textContent = text;
  $("#empty-state").hidden = false;
}

async function open(selection) {
  markSelected(selection);
  $("#empty-state").hidden = true;
  $("#brief-loading").hidden = false;
  try {
    if (selection.kind === "sample") {
      const sample = await getJSON(`/api/samples/${encodeURIComponent(selection.id)}`);
      renderBrief(sample.brief, sample.markdown, { sample: true });
      briefIn();
      document.title = `${briefTitle(sample.brief.role, sample.brief.location)} (sample) · BriefHound`;
    } else {
      const snap = await getJSON(`/api/runs/${encodeURIComponent(selection.id)}?user_id=${USER}`);
      if (snap.status !== "complete") {
        showEmpty("This search has no brief yet", "It is still running or waiting for your answer. Continue it from the workspace.");
        return;
      }
      renderBrief(snap.brief, snap.markdown, { threadId: selection.id });
      briefIn();
      document.title = `${briefTitle(snap.brief.role, snap.brief.location)} · BriefHound`;
    }
    $("#brief-loading").hidden = true;
    window.scrollTo({ top: 0 });
  } catch (err) {
    showEmpty("Couldn't open this brief", err.message || "Please try again.");
  }
}

function route() {
  const selection = parseHash();
  if (selection) return open(selection);
  const latest = runs.find((r) => r.status === "complete");
  if (latest) {
    history.replaceState(null, "", `/briefs#run=${encodeURIComponent(latest.thread_id)}`);
    return open({ kind: "run", id: latest.thread_id });
  }
  markSelected(null);
  showEmpty("No brief yet", "Run a search and its brief will appear here. You can also open one of the samples.");
}

async function init() {
  initBriefView();
  initBriefsMotion();
  loadHealth();
  const [history_, samples_] = await Promise.allSettled([getJSON(`/api/runs?user_id=${USER}`), getJSON("/api/samples"), loadConfig()]);
  runs = history_.status === "fulfilled" ? history_.value : [];
  samples = samples_.status === "fulfilled" ? samples_.value : [];
  if (history_.status === "rejected") toast("Couldn't load your searches");
  // A search started in the workspace but not yet written to the checkpointer shows as in progress.
  const pending = sessionStorage.getItem(RUN_KEY);
  if (pending && !runs.some((r) => r.thread_id === pending)) runs.unshift({ thread_id: pending, status: "running", request: "Current search" });
  renderHistory();
  renderSamples();
  historyIn();
  await route();
}

window.addEventListener("hashchange", route);
init();
