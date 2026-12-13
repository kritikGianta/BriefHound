// BriefHound landing page (/): the "How it works" accordion, the sample brief preview, the footer
// status and old-link redirects. The product itself lives on /app and /briefs.
// Plain ES module, no build step.

import { $, $$, barList, briefTitle, el, fmt, getJSON, loadHealth, moneyShort, OUTLOOK_CLASS, pct, tip, toast } from "./core.js";
import { initLandingMotion, panelIn } from "./motion.js";

// Links from earlier versions of the site, when the scout lived on this page.
const OLD_LINK = /^#(resume|sample|scout)(?:=([A-Za-z0-9_-]{1,64}))?$/.exec(location.hash);
if (OLD_LINK) {
  const [, kind, id] = OLD_LINK;
  if (kind === "sample" && id) location.replace(`/briefs#sample=${id}`);
  else if (kind === "resume" && id) location.replace(`/app#resume=${id}`);
  else location.replace("/app");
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

initLandingMotion();
loadHealth();
loadSamples();
