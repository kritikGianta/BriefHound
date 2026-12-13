// BriefHound workspace (/app): start a search, answer the agent's questions, approve or edit the
// search plan, and watch the run on the live graph. Finished briefs open on /briefs.
// Plain ES module, no build step.

import { $, $$, apiError, briefTitle, el, fmt, getJSON, ID_PATTERN, loadHealth, parseQuestion, RUN_KEY, toast, USER } from "./core.js";
import { createGraphView } from "./graph.js";
import { panelIn } from "./motion.js";

const REVIEW_KEY = "briefhound:review-plan";
const graph = createGraphView($("#agent-graph"), $("#graph-status"));

// POST that answers with Server-Sent Events. EventSource only supports GET, so the stream is read
// with fetch and parsed here.
async function streamEvents(url, body, onEvent) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });
  if (!response.ok || !response.body) throw new Error(await apiError(response));
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n/g, "\n");
    let cut;
    while ((cut = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const data = block
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (!data) continue; // keep-alive comment
      try {
        onEvent(JSON.parse(data));
      } catch (err) {
        console.error("Bad event", err, data);
      }
    }
  }
}

// ---------------------------------------------------------------------------------------------
// Panels: form -> running -> (clarify | plan -> running)* -> done | error

const panels = $$("[data-panel]");
function showPanel(name) {
  for (const panel of panels) panel.hidden = panel.dataset.panel !== name;
  panelIn(panels.find((p) => p.dataset.panel === name));
}
const activePanel = () => panels.find((p) => !p.hidden)?.dataset.panel;

const STEP_OF_NODE = {
  recall: "intake",
  intake: "intake",
  clarify: "intake",
  plan: "plan",
  review_plan: "plan",
  fetch: "fetch",
  analyze: "analyze",
  brief: "brief",
  remember: "brief",
};
const STEP_ORDER = ["intake", "plan", "fetch", "analyze", "brief"];

function resetSteps() {
  for (const li of $$("#steps li")) {
    li.className = "";
    $(".step__detail", li).textContent = "";
  }
  setStep("intake", "Reading your request…");
}

function setStep(step, detail, level) {
  const index = STEP_ORDER.indexOf(step);
  if (index === -1) return;
  $$("#steps li").forEach((li, i) => {
    if (i < index) li.classList.replace("is-active", "is-done") || li.classList.add("is-done");
    if (i === index) {
      li.classList.remove("is-done");
      li.classList.add("is-active");
      li.classList.toggle("is-warn", level === "warning");
      if (detail) $(".step__detail", li).textContent = detail;
    }
  });
}

function finishSteps() {
  for (const li of $$("#steps li")) {
    li.classList.remove("is-active", "is-warn");
    li.classList.add("is-done");
  }
}

// ---- run log tab ----

function clearLog() {
  $("#run-log").replaceChildren();
}

function logLine(event) {
  const list = $("#run-log");
  $(".runlog__empty", list)?.remove();
  list.append(
    el(
      "li",
      { class: `runlog__item${event.level === "warning" ? " is-warn" : ""}` },
      el("span", { class: "runlog__node", text: event.node }),
      el("span", { class: "runlog__msg", text: event.message }),
      event.model ? el("span", { class: "runlog__model", text: event.model.split(":").pop() }) : null,
    ),
  );
}

// ---------------------------------------------------------------------------------------------
// Event handling

let current = null; // { threadId, request, settled, review, pauseKind }

function handleEvent(event) {
  switch (event.type) {
    case "started":
      current.threadId = event.thread_id;
      sessionStorage.setItem(RUN_KEY, event.thread_id);
      break;
    case "step":
      graph?.step(event.node);
      break;
    case "progress": {
      graph?.progress(event);
      logLine(event);
      const step = STEP_OF_NODE[event.node];
      if (step) setStep(step, event.message, event.level);
      break;
    }
    case "interrupt":
      current.settled = true;
      current.threadId = event.thread_id || current.threadId;
      current.pauseKind = event.kind || "clarify";
      sessionStorage.setItem(RUN_KEY, current.threadId);
      graph?.pause(current.pauseKind);
      if (current.pauseKind === "plan_review") showPlanReview(event);
      else showClarify(event);
      break;
    case "complete":
      current.settled = true;
      finishSteps();
      sessionStorage.removeItem(RUN_KEY);
      showDone(event.brief, current.threadId);
      loadPreferences();
      break;
    case "error":
      current.settled = true;
      graph?.failed();
      showError(event.message);
      break;
    default:
      break;
  }
}

async function runStream(url, body) {
  try {
    await streamEvents(url, body, handleEvent);
    if (!current.settled && current.threadId) await recover(current.threadId);
    else if (!current.settled) showError("The connection closed before the run started.");
  } catch (err) {
    if (current.threadId && !current.settled) await recover(current.threadId);
    else showError(err.message || "Network error");
  } finally {
    setBusy(false);
  }
}

// The stream dropped (proxy timeout, sleep, flaky Wi-Fi). The run keeps going server side and is
// checkpointed, so poll its state until it settles.
async function recover(threadId, attempts = 40) {
  for (let i = 0; i < attempts; i++) {
    let snap;
    try {
      snap = await getJSON(`/api/runs/${threadId}?user_id=${USER}`);
    } catch {
      snap = null;
    }
    if (snap?.status === "complete") {
      graph?.replay(snap.log, { review: current.review });
      return handleEvent({ type: "complete", ...snap });
    }
    if (snap?.status === "awaiting_input") {
      graph?.replay(snap.log, { review: current.review });
      return handleEvent({ type: "interrupt", thread_id: threadId, ...snap.interrupt });
    }
    if (snap?.status === "incomplete") break;
    await new Promise((r) => setTimeout(r, 3000));
  }
  showError("Lost track of this run. Please start it again.");
}

let setupNeeded = false; // true when the server has no API keys: searching is disabled

function setBusy(busy) {
  const button = $("#submit-btn");
  button.disabled = busy || setupNeeded;
  button.replaceChildren(...(busy ? [el("span", { class: "spinner", "aria-hidden": "true" }), "Starting…"] : ["Scout the market"]));
}

function startRun(text) {
  const review = $("#review-plan").checked;
  current = { threadId: null, request: text, settled: false, review };
  $("#running-request").textContent = text;
  resetSteps();
  clearLog();
  graph?.start({ review });
  showPanel("running");
  setBusy(true);
  runStream("/api/runs", { request: text, user_id: USER, review_plan: review });
}

function resumeRun(answer, stepText) {
  current.settled = false;
  graph?.resumed(current.pauseKind);
  showPanel("running");
  if (stepText) setStep(current.pauseKind === "plan_review" ? "fetch" : "intake", stepText);
  runStream(`/api/runs/${current.threadId}/resume`, { answer, user_id: USER });
}

// ---------------------------------------------------------------------------------------------
// Clarify

function showClarify(event) {
  current.questions = event.questions || [];
  $("#clarify-round").textContent =
    event.round > 1
      ? `Round ${event.round} of ${event.max_rounds}. After this I'll go with sensible defaults.`
      : "Your answers make the brief sharper. Leave a field blank if you have no preference.";
  const container = $("#clarify-questions");
  container.replaceChildren(
    ...current.questions.map((raw, i) => {
      const { prompt, options } = parseQuestion(raw);
      const id = `answer-${i}`;
      const input = el("input", { type: "text", id, name: id, maxlength: 200, autocomplete: "off" });
      const chips = options.length
        ? el(
            "div",
            { class: "chips", role: "group", "aria-label": "Suggested answers" },
            options.map((option) =>
              el("button", {
                type: "button",
                class: "chip",
                text: option,
                "aria-pressed": "false",
                onclick: (e) => {
                  input.value = option;
                  $$(".chip", e.currentTarget.parentElement).forEach((c) => c.setAttribute("aria-pressed", String(c === e.currentTarget)));
                },
              }),
            ),
          )
        : null;
      input.addEventListener("input", () => chips && $$(".chip", chips).forEach((c) => c.setAttribute("aria-pressed", String(c.textContent === input.value))));
      return el("div", { class: "question" }, el("label", { for: id, text: prompt }), chips, input);
    }),
  );
  showPanel("clarify");
  $("#answer-0")?.focus({ preventScroll: true });
}

$("#clarify-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const answers = current.questions.map((_, i) => $(`#answer-${i}`).value.trim());
  resumeRun(answers.some(Boolean) ? answers : "no preference", "Thanks, updating the request…");
});
$("#skip-clarify").addEventListener("click", () => resumeRun("no preference", "Going with sensible defaults…"));

// ---------------------------------------------------------------------------------------------
// Plan review: approve as proposed, or edit titles, exclusions, location and date range

let proposed = null; // the plan as the agent proposed it

// An editable list of pills with an "add" field: used for job titles and for exclusions.
function chipList({ list, input, button, max, noun, placeholder, clean }) {
  let items = [];
  const render = () => {
    $(list).replaceChildren(
      ...items.map((item, i) =>
        el(
          "li",
          { class: "title-pill" },
          el("span", { text: item }),
          el("button", {
            type: "button",
            class: "title-pill__x",
            "aria-label": `Remove ${item}`,
            text: "×",
            onclick: () => {
              items.splice(i, 1);
              render();
              syncPlanButton();
            },
          }),
        ),
      ),
    );
    const full = items.length >= max;
    $(input).disabled = full;
    $(button).disabled = full;
    $(input).placeholder = full ? `${max} is the maximum` : placeholder;
  };
  const add = () => {
    const field = $(input);
    const value = clean(field.value);
    if (!value) return;
    if (items.some((t) => t.toLowerCase() === value.toLowerCase())) {
      toast(`That ${noun} is already in the plan`);
    } else if (items.length < max) {
      items.push(value);
      render();
      syncPlanButton();
    }
    field.value = "";
    field.focus();
  };
  $(button).addEventListener("click", add);
  $(input).addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      add();
    }
  });
  return {
    get: () => [...items],
    set: (values) => {
      items = [...(values || [])];
      render();
    },
  };
}

const titles = chipList({
  list: "#plan-titles",
  input: "#plan-title-input",
  button: "#plan-title-add",
  max: 5,
  noun: "title",
  placeholder: "Add a title, then press Enter",
  clean: (v) => v.trim().replace(/\s+/g, " "),
});
const excludes = chipList({
  list: "#plan-excludes",
  input: "#plan-exclude-input",
  button: "#plan-exclude-add",
  max: 8,
  noun: "word",
  placeholder: "Add a word, then press Enter",
  clean: (v) => v.trim().replace(/\s+/g, " ").toLowerCase(),
});

const sameList = (a, b) => a.length === b.length && a.every((t, i) => t === b[i]);

function planEdits() {
  if (!proposed) return {};
  const edits = {};
  if (!sameList(titles.get(), proposed.title_variants)) edits.title_variants = titles.get();
  if (!sameList(excludes.get(), proposed.exclude_terms || [])) edits.exclude_terms = excludes.get();
  const location = $("#plan-location").value.trim();
  if (location !== (proposed.location || "")) edits.location = location;
  const days = Number($("#plan-days").value);
  if (days !== proposed.max_days_old) edits.max_days_old = days;
  return edits;
}

function syncPlanButton() {
  const edited = Object.keys(planEdits()).length > 0;
  $("#plan-submit").textContent = edited ? "Search with my changes" : "Approve and search";
  $("#plan-reset").hidden = !edited;
  $("#plan-error").hidden = true;
}

function fillPlan(plan) {
  titles.set(plan.title_variants);
  excludes.set(plan.exclude_terms);
  $("#plan-location").value = plan.location || "";
  $("#plan-location").placeholder = `Leave empty to search all of ${plan.country || "the country"}`;
  const days = $("#plan-days");
  if (![...days.options].some((o) => Number(o.value) === plan.max_days_old)) {
    days.append(el("option", { value: plan.max_days_old, text: `Last ${plan.max_days_old} days` }));
  }
  days.value = String(plan.max_days_old);
  syncPlanButton();
}

function showPlanReview(event) {
  proposed = event.plan || null;
  if (!proposed) {
    resumeRun("approve");
    return;
  }
  $("#plan-why").textContent = proposed.rationale || "";
  $("#plan-why").hidden = !proposed.rationale;
  fillPlan(proposed);
  setStep("plan", "Plan ready, waiting for your approval");
  showPanel("plan");
  $("#plan-submit").focus({ preventScroll: true });
}

$("#plan-location").addEventListener("input", syncPlanButton);
$("#plan-days").addEventListener("change", syncPlanButton);
$("#plan-reset").addEventListener("click", () => proposed && fillPlan(proposed));

$("#plan-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (!titles.get().length) {
    $("#plan-error").textContent = "Keep at least one job title to search.";
    $("#plan-error").hidden = false;
    return;
  }
  const edits = planEdits();
  const edited = Object.keys(edits).length > 0;
  resumeRun(edited ? edits : { approve: true }, edited ? "Searching with your changes…" : "Plan approved, searching…");
});

// ---------------------------------------------------------------------------------------------
// Done / error

function showDone(brief, threadId) {
  $("#done-title").textContent = `${briefTitle(brief.role, brief.location) || "Market"} brief is ready`;
  $("#view-brief").href = threadId ? `/briefs#run=${encodeURIComponent(threadId)}` : "/briefs";
  $("#done-meta").textContent = `${fmt(brief.metrics?.relevant_postings)} postings analysed · outlook ${brief.hiring_outlook}`;
  showPanel("done");
}

function showError(message) {
  $("#error-text").textContent = message || "Please try again.";
  showPanel("error");
}

$("#new-run").addEventListener("click", () => {
  graph?.reset();
  showPanel("form");
  $("#request-input").focus();
});
$("#retry-run").addEventListener("click", () => {
  graph?.reset();
  showPanel("form");
  if (current?.request) $("#request-input").value = current.request;
  $("#request-input").focus();
});

// ---------------------------------------------------------------------------------------------
// Form

const input = $("#request-input");
const inputError = $("#request-error");

$("#request-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (setupNeeded) {
    $("#setup-callout").scrollIntoView({ block: "center", behavior: "smooth" });
    return;
  }
  const text = input.value.trim();
  if (text.length < 3) {
    inputError.textContent = "Describe the role in a few words, for example “Data Analyst, Bangalore”.";
    inputError.hidden = false;
    input.focus();
    return;
  }
  inputError.hidden = true;
  startRun(text);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("#request-form").requestSubmit();
  }
});

function pickExample(text, button) {
  if (activePanel() !== "form") return;
  input.value = text;
  inputError.hidden = true;
  $$("[data-example]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
  input.focus({ preventScroll: true });
}
document.addEventListener("click", (e) => {
  const button = e.target.closest("[data-example]");
  if (button) pickExample(button.dataset.example, button);
});
input.addEventListener("input", () => $$("[data-example]").forEach((b) => b.setAttribute("aria-pressed", "false")));

for (const button of $$(".toggle__btn")) {
  button.addEventListener("click", () => {
    $$(".toggle__btn").forEach((b) => {
      b.classList.toggle("is-on", b === button);
      b.setAttribute("aria-pressed", String(b === button));
    });
    $$("#examples li").forEach((li) => (li.hidden = li.dataset.kind !== button.dataset.filter));
  });
}

// The plan-review switch remembers its last setting in this browser.
const review = $("#review-plan");
if (localStorage.getItem(REVIEW_KEY) === "off") review.checked = false;
review.addEventListener("change", () => localStorage.setItem(REVIEW_KEY, review.checked ? "on" : "off"));

// ---------------------------------------------------------------------------------------------
// Graph / log tabs

const tabs = [$("#tab-graph"), $("#tab-log")];
function selectTab(tab) {
  for (const t of tabs) {
    const on = t === tab;
    t.setAttribute("aria-selected", String(on));
    t.tabIndex = on ? 0 : -1;
    $(`#${t.getAttribute("aria-controls")}`).hidden = !on;
  }
}
tabs.forEach((tab, i) => {
  tab.addEventListener("click", () => selectTab(tab));
  tab.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const next = tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
    selectTab(next);
    next.focus();
  });
});

// ---------------------------------------------------------------------------------------------
// Preferences, health, session recovery

async function loadPreferences() {
  try {
    const prefs = await getJSON(`/api/preferences/${USER}`);
    const defaults = prefs.defaults || {};
    const bits = [];
    if (defaults.currency) bits.push(`currency ${defaults.currency}`);
    if (defaults.work_mode) bits.push(defaults.work_mode);
    if (defaults.country_code) bits.push(`country ${defaults.country_code.toUpperCase()}`);
    const recent = (prefs.recent_searches || [])[0];
    if (!bits.length && !recent) {
      $("#prefs").hidden = true;
      return;
    }
    $("#prefs-text").textContent = `Remembered: ${bits.join(", ") || "no defaults"}${recent ? ` · last search ${recent}` : ""}`;
    $("#prefs").hidden = false;
  } catch {
    $("#prefs").hidden = true;
  }
}

$("#forget-prefs").addEventListener("click", async () => {
  try {
    const response = await fetch(`/api/preferences/${USER}`, { method: "DELETE" });
    if (!response.ok) throw new Error(await apiError(response));
    $("#prefs").hidden = true;
    toast("Preferences forgotten");
  } catch (err) {
    toast(err.message);
  }
});

async function checkHealth() {
  const health = await loadHealth();
  const dot = $("#health-dot");
  if (!health) {
    dot.className = "status-dot is-down";
    $("#meta-health").textContent = "Service unreachable";
    return;
  }
  if (health.configured === false) {
    setupNeeded = true;
    dot.className = "status-dot is-warn";
    $("#meta-health").textContent = "Setup needed";
    $("#meta-sources").textContent = "API keys missing: searching is disabled";
    $("#setup-missing").replaceChildren(...(health.setup?.missing || []).map((text) => el("li", { text })));
    $("#setup-callout").hidden = false;
    $("#submit-btn").disabled = true;
    return;
  }
  const name = (p) => p.charAt(0).toUpperCase() + p.slice(1);
  dot.className = "status-dot is-ok";
  $("#meta-health").textContent = "Online";
  $("#meta-sources").textContent = `Live postings from ${health.providers.map(name).join(" and ")} · ${health.models.length}-model fallback chain`;
}

// Pick up a run that was in flight when the page was reloaded, or one linked from /briefs.
async function resumeFromSession() {
  const threadId = sessionStorage.getItem(RUN_KEY);
  if (!threadId) return;
  try {
    const snap = await getJSON(`/api/runs/${threadId}?user_id=${USER}`);
    const reviewed = (snap.log || []).some((e) => e.node === "review_plan") || snap.interrupt?.kind === "plan_review";
    current = { threadId, request: snap.request_text, settled: false, review: reviewed };
    $("#running-request").textContent = snap.request_text || "";
    for (const event of snap.log || []) logLine(event);
    if (snap.status === "awaiting_input") {
      graph?.replay(snap.log, { review: reviewed });
      handleEvent({ type: "interrupt", thread_id: threadId, ...snap.interrupt });
    } else if (snap.status === "running") {
      resetSteps();
      graph?.replay(snap.log, { review: reviewed });
      showPanel("running");
      await recover(threadId);
    } else {
      sessionStorage.removeItem(RUN_KEY);
    }
  } catch {
    sessionStorage.removeItem(RUN_KEY);
  }
}

// /briefs links unfinished runs here (/app#resume=id) so the question can be answered.
const resumeLink = /^#resume=(.+)$/.exec(location.hash);
if (resumeLink && ID_PATTERN.test(decodeURIComponent(resumeLink[1]))) {
  sessionStorage.setItem(RUN_KEY, decodeURIComponent(resumeLink[1]));
  history.replaceState(null, "", "/app");
}
// A request can be prefilled with /app#q=Data%20Analyst%2C%20Pune.
const prefill = /^#q=(.+)$/.exec(location.hash);
if (prefill) {
  input.value = decodeURIComponent(prefill[1]).slice(0, 300);
  history.replaceState(null, "", "/app");
}

checkHealth();
loadPreferences();
resumeFromSession();
