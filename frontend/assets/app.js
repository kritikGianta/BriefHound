// BriefHound landing page: the live scout (form -> running -> clarify -> done), the sample
// preview and the accordion. Finished briefs open on /briefs. Plain ES module, no build step.

import {
  $,
  $$,
  apiError,
  barList,
  briefTitle,
  el,
  fmt,
  getJSON,
  ID_PATTERN,
  loadHealth,
  moneyShort,
  OUTLOOK_CLASS,
  parseQuestion,
  pct,
  RUN_KEY,
  tip,
  toast,
  USER,
} from "./core.js";
import { initLandingMotion, panelIn } from "./motion.js";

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
// Scout widget state machine: form -> running -> (clarify -> running)* -> done | error

const panels = $$("[data-panel]");
function showPanel(name) {
  for (const panel of panels) panel.hidden = panel.dataset.panel !== name;
}

const STEP_OF_NODE = {
  recall: "intake",
  intake: "intake",
  clarify: "intake",
  plan: "plan",
  fetch: "fetch",
  compute_metrics: "analyze",
  analyze_batch: "analyze",
  merge_skills: "analyze",
  write_brief: "brief",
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

let current = null; // { threadId, request, settled }

function handleEvent(event) {
  switch (event.type) {
    case "started":
      current.threadId = event.thread_id;
      sessionStorage.setItem(RUN_KEY, event.thread_id);
      break;
    case "progress": {
      const step = STEP_OF_NODE[event.node];
      if (step) setStep(step, event.message, event.level);
      break;
    }
    case "interrupt":
      current.settled = true;
      showClarify(event);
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
    if (snap?.status === "complete") return handleEvent({ type: "complete", ...snap });
    if (snap?.status === "awaiting_input") return handleEvent({ type: "interrupt", thread_id: threadId, ...snap.interrupt });
    if (snap?.status === "incomplete") break;
    await new Promise((r) => setTimeout(r, 3000));
  }
  showError("Lost track of this run. Please start it again.");
}

function setBusy(busy) {
  const button = $("#submit-btn");
  button.disabled = busy;
  button.replaceChildren(...(busy ? [el("span", { class: "spinner", "aria-hidden": "true" }), "Starting…"] : ["Scout the market"]));
}

function startRun(text) {
  current = { threadId: null, request: text, settled: false };
  $("#running-request").textContent = text;
  resetSteps();
  showPanel("running");
  setBusy(true);
  $("#scout").scrollIntoView({ block: "nearest" });
  runStream("/api/runs", { request: text, user_id: USER });
}

function resumeRun(answer) {
  current.settled = false;
  showPanel("running");
  setStep("intake", "Thanks, updating the request…");
  runStream(`/api/runs/${current.threadId}/resume`, { answer, user_id: USER });
}

// ---- clarify ----

function showClarify(event) {
  current.threadId = event.thread_id || current.threadId;
  current.questions = event.questions || [];
  sessionStorage.setItem(RUN_KEY, current.threadId);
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
  resumeRun(answers.some(Boolean) ? answers : "no preference");
});
$("#skip-clarify").addEventListener("click", () => resumeRun("no preference"));

// ---- done / error ----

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
  showPanel("form");
  $("#request-input").focus();
});
$("#retry-run").addEventListener("click", () => {
  showPanel("form");
  if (current?.request) $("#request-input").value = current.request;
  $("#request-input").focus();
});

// ---- form ----

const input = $("#request-input");
const inputError = $("#request-error");

$("#request-form").addEventListener("submit", (e) => {
  e.preventDefault();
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
// Example requests (the "time slot" list) fill the request box.
const activePanel = () => panels.find((p) => !p.hidden)?.dataset.panel;
function pickExample(text, button) {
  const state = activePanel();
  if (state === "running" || state === "clarify") {
    toast("Finish the current run first");
    return;
  }
  if (state !== "form") showPanel("form");
  input.value = text;
  inputError.hidden = true;
  $$(".slot").forEach((s) => s.classList.toggle("is-picked", s === button));
  input.focus({ preventScroll: true });
}
document.addEventListener("click", (e) => {
  const button = e.target.closest("[data-example]");
  if (button) pickExample(button.dataset.example, button);
});
input.addEventListener("input", () => $$(".slot.is-picked").forEach((s) => s.classList.remove("is-picked")));

for (const button of $$(".toggle__btn")) {
  button.addEventListener("click", () => {
    $$(".toggle__btn").forEach((b) => {
      b.classList.toggle("is-on", b === button);
      b.setAttribute("aria-pressed", String(b === button));
    });
    $$("#slots li").forEach((li) => (li.hidden = li.dataset.kind !== button.dataset.filter));
  });
}

// ---------------------------------------------------------------------------------------------
// "How it works" accordion: advances on its own until the visitor picks an item.

const acc = $("#acc");
const accItems = $$(".acc__item");
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
let accTimer;
function setAcc(index, byUser = false) {
  accItems.forEach((item, i) => {
    item.classList.toggle("is-active", i === index);
    item.setAttribute("aria-expanded", String(i === index));
  });
  $$("[data-visual]").forEach((panel) => (panel.hidden = panel.dataset.visual !== String(index)));
  panelIn($(`[data-visual="${index}"]`));
  const bar = $(".acc__progress span", accItems[index]);
  bar.style.animation = "none";
  void bar.offsetWidth; // restart the progress animation
  bar.style.animation = "";
  clearTimeout(accTimer);
  if (byUser) {
    acc.classList.remove("is-auto");
    return;
  }
  accTimer = setTimeout(() => setAcc((index + 1) % accItems.length), 7000);
}
accItems.forEach((item, i) => item.addEventListener("click", () => setAcc(i, true)));
if (!reduceMotion && "IntersectionObserver" in window) {
  const observer = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) {
      observer.disconnect();
      acc.classList.add("is-auto");
      setAcc(0);
    }
  }, { threshold: 0.4 });
  observer.observe(acc);
}


// ---------------------------------------------------------------------------------------------
// Samples, preferences, health

const sampleCache = new Map();
let currentSample = null;

async function fetchSample(name) {
  if (!sampleCache.has(name)) sampleCache.set(name, await getJSON(`/api/samples/${encodeURIComponent(name)}`));
  return sampleCache.get(name);
}

async function loadSamples() {
  const list = $("#samples-list");
  try {
    const samples = await getJSON("/api/samples");
    if (!samples.length) {
      list.replaceChildren(el("p", { class: "muted center pad", text: "No samples saved yet." }));
      return;
    }
    $("#sample-tabs").replaceChildren(
      ...samples.map((s, i) =>
        el("button", {
          type: "button",
          role: "tab",
          class: "tab",
          id: `tab-${s.name}`,
          "aria-selected": String(i === 0),
          "aria-controls": "samples-list",
          text: briefTitle(s.role, s.location),
          onclick: () => selectSample(s.name),
        }),
      ),
    );
    await selectSample(samples[0].name);
  } catch {
    list.replaceChildren(el("p", { class: "muted center pad", text: "Samples are unavailable right now." }));
  }
}

async function selectSample(name) {
  currentSample = name;
  $$("#sample-tabs .tab").forEach((t) => t.setAttribute("aria-selected", String(t.id === `tab-${name}`)));
  try {
    renderPreview(await fetchSample(name));
    panelIn($("#samples-list"));
  } catch (err) {
    toast(err.message);
  }
}

// A compact, real preview of a saved sample inside the showcase window.
function renderPreview({ brief, interaction }) {
  const m = brief.metrics || {};
  const salary = m.salary || {};
  const rounds = interaction?.clarifications || [];
  const asked = rounds.reduce((n, r) => n + (r.questions || []).length, 0);
  $("#sample-caption").textContent = asked
    ? `Started as “${interaction.request}”. The agent asked ${asked} question${asked > 1 ? "s" : ""}, got “${rounds[rounds.length - 1].answer}”, then searched.`
    : `“${interaction?.request || brief.role}” was clear, so the agent went straight to the search.`;
  const side = el(
    "div",
    { class: "pv__side", "aria-hidden": "true" },
    ["Brief", "Pay", "Skills", "Employers", "Evidence"].map((label, i) => el("span", { class: i === 0 ? "is-on" : "" }, label)),
  );
  const stats = [
    ["Relevant postings", fmt(m.relevant_postings)],
    ["Median pay", salary.median ? moneyShort(salary.median, salary.currency) : "–"],
    ["Employers", fmt(m.distinct_employers)],
    ["Market size", m.total_available ? `~${fmt(m.total_available)}` : "–"],
  ];
  const main = el(
    "div",
    { class: "pv__main" },
    el(
      "div",
      { class: "pv__title" },
      el("h3", { text: briefTitle(brief.role, brief.location) }),
      el("span", { class: OUTLOOK_CLASS[brief.hiring_outlook] || "" }, el("span", { class: "outlook__badge", text: brief.hiring_outlook })),
    ),
    el("p", { class: "pv__sub", text: brief.outlook_reason }),
    el("div", { class: "pv__stats" }, stats.map(([k, v]) => el("div", {}, el("small", { text: k }), el("b", { text: v })))),
    el(
      "div",
      { class: "pv__bars" },
      barList((brief.top_skills || []).slice(0, 5), {
        label: (s) => s.skill,
        value: (s) => s.share,
        valueText: (s) => pct(s.share),
        ariaLabel: "Top skills",
        tooltip: (s) => tip(s.skill, `${fmt(s.postings)} of ${fmt(brief.postings_with_skills)} postings that name skills`),
      }),
    ),
  );
  const log = el(
    "div",
    { class: "pv__log" },
    el("h4", {}, el("i", { class: "dot dot--green" }), "Run log"),
    el("ol", {}, (interaction?.progress || []).slice(0, 8).map((line) => el("li", { text: line }))),
  );
  $("#samples-list").replaceChildren(side, main, log);
}

$("#open-sample").addEventListener("click", () => {
  if (currentSample) location.href = `/briefs#sample=${encodeURIComponent(currentSample)}`;
});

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
  const name = (p) => p.charAt(0).toUpperCase() + p.slice(1);
  dot.className = "status-dot is-ok";
  $("#meta-health").textContent = "Online";
  $("#meta-providers").textContent = `Live postings from ${health.providers.map(name).join(" and ")}`;
  $("#meta-models").textContent = health.models.length > 1 ? `${health.models.length}-model fallback chain` : "1 model configured";
}

// Pick up a run that was in flight when the page was reloaded.
async function resumeFromSession() {
  const threadId = sessionStorage.getItem(RUN_KEY);
  if (!threadId) return;
  try {
    const snap = await getJSON(`/api/runs/${threadId}?user_id=${USER}`);
    current = { threadId, request: snap.request_text, settled: false };
    $("#running-request").textContent = snap.request_text || "";
    if (snap.status === "awaiting_input") {
      handleEvent({ type: "interrupt", thread_id: threadId, ...snap.interrupt });
    } else if (snap.status === "running") {
      resetSteps();
      showPanel("running");
      await recover(threadId);
    } else {
      sessionStorage.removeItem(RUN_KEY);
    }
  } catch {
    sessionStorage.removeItem(RUN_KEY);
  }
}

// Old deep links to a sample (/#sample=name) now live on the briefs page.
const sampleLink = /^#sample=([A-Za-z0-9_-]{1,64})$/.exec(location.hash);
if (sampleLink) location.replace(`/briefs#sample=${sampleLink[1]}`);

// The briefs page links unfinished runs here (/#resume=id) so the question can be answered.
const resumeLink = /^#resume=(.+)$/.exec(location.hash);
if (resumeLink && ID_PATTERN.test(resumeLink[1])) {
  sessionStorage.setItem(RUN_KEY, resumeLink[1]);
  history.replaceState(null, "", "/#scout");
  $("#scout").scrollIntoView({ block: "start" });
}

initLandingMotion();
checkHealth();
loadSamples();
loadPreferences();
resumeFromSession();
