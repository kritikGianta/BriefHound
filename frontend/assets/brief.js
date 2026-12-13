// Renders a finished brief into the #brief markup (briefs page). Shared charts follow the
// validated palette in styles.css; every mark has a tooltip and the skills chart a table view.

import {
  $,
  attachTooltip,
  barList,
  briefTitle,
  displayName,
  el,
  fmt,
  getJSON,
  money,
  moneyShort,
  nf,
  OUTLOOK_CLASS,
  parseQuestion,
  pct,
  relativeDate,
  share,
  tip,
  toast,
} from "./core.js";

let confidenceRule = { high_min: 25, medium_min: 10 };
let blobUrls = [];

export function renderBrief(brief, markdown, { threadId, sample } = {}) {
  const m = brief.metrics || {};
  const salary = m.salary || {};
  const notes = brief.run_notes || {};

  $("#brief-eyebrow").textContent = sample ? "Sample brief" : "Talent market brief";
  $("#brief-title").textContent = briefTitle(brief.role, brief.location) || "Market brief";
  const sources = Object.keys(m.sources || {}).map(displayName).join(" and ") || "job boards";
  $("#brief-subtitle").textContent = `Generated ${relativeDate(brief.generated_at)} from ${fmt(m.relevant_postings)} relevant postings on ${sources}.`;

  // Downloads: live runs use the API; samples are served from memory.
  blobUrls.forEach((u) => URL.revokeObjectURL(u));
  blobUrls = [];
  const slug = (brief.role || "brief").toLowerCase().replace(/[^a-z0-9]+/g, "-");
  const md = $("#download-md");
  const js = $("#download-json");
  if (threadId) {
    md.href = `/api/runs/${threadId}/brief.md`;
    js.href = `/api/runs/${threadId}/brief.json`;
  } else {
    const mdUrl = URL.createObjectURL(new Blob([markdown || ""], { type: "text/markdown" }));
    const jsUrl = URL.createObjectURL(new Blob([JSON.stringify(brief, null, 2)], { type: "application/json" }));
    blobUrls.push(mdUrl, jsUrl);
    md.href = mdUrl;
    js.href = jsUrl;
  }
  md.setAttribute("download", `briefhound-${slug}.md`);
  js.setAttribute("download", `briefhound-${slug}.json`);
  $("#copy-md").onclick = async () => {
    try {
      await navigator.clipboard.writeText(markdown || "");
      toast("Brief copied as Markdown");
    } catch {
      toast("Copy failed. Use the Markdown download instead.");
    }
  };

  // Outlook
  $("#outlook").className = `outlook card ${OUTLOOK_CLASS[brief.hiring_outlook] || "outlook--warn"}`;
  $("#outlook").replaceChildren(
    el("div", {}, el("p", { class: "outlook__label", text: "Hiring outlook" }), el("span", { class: "outlook__badge", text: brief.hiring_outlook })),
    el("p", { class: "outlook__reason", text: brief.outlook_reason }),
  );

  // Headline tiles
  const r = m.recency || {};
  const dated = (r.within_7_days || 0) + (r.within_30_days || 0) + (r.older || 0);
  const tiles = [
    {
      label: "Relevant postings",
      value: fmt(m.relevant_postings),
      note: !m.relevant_postings ? `none of ${fmt(m.filtered_irrelevant || 0)} returned postings matched` : m.total_available ? `of ~${fmt(m.total_available)} the job boards report` : `${fmt(m.postings_fetched)} fetched`,
    },
    {
      label: "Median pay",
      value: salary.median ? moneyShort(salary.median, salary.currency) : "Not enough data",
      note: salary.disclosed ? `per ${salary.period || "year"}, from ${fmt(salary.disclosed)} disclosed salaries` : m.relevant_postings ? "Too few postings disclose pay" : "No matching postings",
    },
    {
      label: "Hiring employers",
      value: fmt(m.distinct_employers),
      note: m.top5_employer_share !== undefined ? `top 5 post ${pct(m.top5_employer_share)} of roles` : "",
    },
    {
      label: "Posted in last 7 days",
      value: dated ? pct(share(r.within_7_days || 0, dated)) : "–",
      note: dated ? `${fmt(r.within_7_days)} of ${fmt(dated)} dated postings` : "No posting dates",
    },
  ];
  $("#tiles").replaceChildren(
    ...tiles.map((t) => el("div", { class: "card tile" }, el("p", { class: "tile__label", text: t.label }), el("p", { class: "tile__value", text: t.value }), el("p", { class: "tile__note", text: t.note }))),
  );

  // Summary and recommendations
  $("#summary").textContent = brief.summary;
  const rec = brief.recommendations || {};
  const band = rec.salary_band;
  $("#recs").replaceChildren(
    el("div", {}, el("dt", { text: "Job title" }), el("dd", {}, rec.job_title || "–", rec.title_rationale ? el("small", { text: rec.title_rationale }) : null)),
    el(
      "div",
      {},
      el("dt", { text: "Salary band" }),
      el("dd", {}, band ? `${money(band.low, band.currency)} – ${nf.format(band.high)} per ${band.period}` : "Not enough disclosed salaries", band?.basis ? el("small", { text: band.basis }) : null),
    ),
    el(
      "div",
      {},
      el("dt", { text: "Lead with" }),
      el("dd", {}, (rec.lead_skills || []).length ? el("div", { class: "tags" }, rec.lead_skills.map((s) => el("span", { class: "tag", text: s }))) : rec.lead_skills_note || "No skill was mentioned often enough"),
    ),
  );

  // Insights, each able to open the postings behind it
  const postingsById = new Map((brief.evidence || []).map((p) => [p.id, p]));
  const rows = new Map((brief.evidence_table || []).map((r) => [r.key, r]));
  $("#insights").replaceChildren(
    ...(brief.insights || []).map((ins, i) =>
      el(
        "li",
        { class: "insight" },
        el(
          "div",
          { class: "insight__meta" },
          el("span", { class: "insight__dim", text: ins.dimension }),
          el("span", { class: `conf conf--${ins.confidence}`, text: `${ins.confidence} confidence` }),
          el("span", { text: `${fmt(ins.supporting_postings)} postings` }),
        ),
        el("p", { text: ins.finding }),
        insightPostings(ins, i, rows, postingsById, salary.currency),
      ),
    ),
  );
  if (!(brief.insights || []).length) $("#insights").append(el("li", { class: "empty", text: "No insight met the evidence bar for this run." }));
  $("#confidence-legend").textContent =
    `Confidence comes from how many postings back an insight: High needs ${confidenceRule.high_min}+, Medium ${confidenceRule.medium_min}-${confidenceRule.high_min - 1}, Low fewer than ${confidenceRule.medium_min}. ` +
    "Every number in an insight must match a computed statistic, otherwise the insight is dropped.";

  renderPay(salary);
  renderFreshness(r, dated);
  renderSkills(brief.top_skills || [], brief.postings_with_skills, m.relevant_postings);
  renderEmployers(m.top_employers || [], m.postings_with_employer || m.relevant_postings);
  renderNotes(notes, brief.recommendations);
  renderEvidence(brief.evidence || [], salary.currency);
  $("#markdown").textContent = markdown || "";

  const section = $("#brief");
  section.hidden = false;
  return section;
}

// ---------------------------------------------------------------------------------------------
// Insight -> postings. Each cited evidence row carries the ids of the postings it counts; an
// insight citing two figures shows one tab per figure (rows with the same postings are merged).

const ROW_LABEL = {
  "demand.relevant_postings": "All relevant postings",
  "demand.market_size": "All relevant postings",
  "demand.unmatched": "Matching postings",
  "demand.posted_last_7_days": "Posted in the last 7 days",
  "demand.posted_last_30_days": "Posted in the last 30 days",
  "competition.top_employers": "Top 5 employers",
  "competition.top5_share": "Top 5 employers",
  "competition.distinct_employers": "Name an employer",
  "pay.disclosure": "Disclose pay",
  "pay.median": "Disclose pay",
  "pay.middle_50": "Disclose pay",
  "pay.range": "Disclose pay",
  "skills.coverage": "Name a skill",
};
const PAGE = 12;

function rowLabel(row) {
  if (ROW_LABEL[row.key]) return ROW_LABEL[row.key];
  if (row.key.startsWith("skill.")) return `Ask for ${row.value.split(" is requested")[0]}`;
  return row.key;
}

function postingGroups(insight, rows) {
  const groups = [];
  for (const key of insight.evidence_keys || []) {
    const row = rows.get(key);
    if (!row || !(row.posting_ids || []).length) continue;
    const signature = row.posting_ids.join("|");
    const same = groups.find((g) => g.signature === signature);
    if (same) continue;
    groups.push({ signature, label: rowLabel(row), value: row.value, ids: row.posting_ids, pay: key.startsWith("pay.") });
  }
  // Briefs saved before the evidence table existed still have the union on the insight.
  if (!groups.length && (insight.posting_ids || []).length) groups.push({ label: "Postings", value: "", ids: insight.posting_ids, pay: false });
  return groups;
}

const shortDate = (iso) => {
  const d = iso ? new Date(iso) : null;
  return d && !Number.isNaN(d.getTime()) ? d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : "";
};

function postingList(group, postingsById, currency, limit) {
  let items = group.ids.map((id) => postingsById.get(id)).filter(Boolean);
  if (group.pay) items = [...items].sort((a, b) => (b.annual_pay || 0) - (a.annual_pay || 0));
  const list = el(
    "ul",
    { class: "plist" },
    items.slice(0, limit).map((p) => {
      const url = safeUrl(p.url);
      const facts = [p.company || "Unnamed employer", p.location, shortDate(p.posted) && `posted ${shortDate(p.posted)}`].filter(Boolean).join(" · ");
      return el(
        "li",
        { class: "plist__item" },
        el(
          "div",
          { class: "plist__main" },
          url ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer nofollow", text: p.title }) : el("span", { text: p.title }),
          el("span", { class: "plist__facts", text: facts }),
        ),
        p.annual_pay ? el("span", { class: "plist__pay", text: `${moneyShort(p.annual_pay, currency)}/yr` }) : null,
      );
    }),
  );
  const more = items.length > limit ? el("button", { type: "button", class: "link-btn", text: `Show all ${fmt(items.length)}` }) : null;
  return { list, more, count: items.length };
}

function insightPostings(insight, index, rows, postingsById, currency) {
  const groups = postingGroups(insight, rows);
  if (!groups.length) return null;
  const panelId = `insight-postings-${index}`;
  const panel = el("div", { class: "insight__postings", id: panelId, hidden: true });
  let active = 0;

  function draw(limit = PAGE) {
    const group = groups[active];
    const { list, more, count } = postingList(group, postingsById, currency, limit);
    if (more) more.addEventListener("click", () => draw(Infinity));
    const tabs =
      groups.length > 1
        ? el(
            "div",
            { class: "plist__tabs", role: "group", "aria-label": "Figures cited by this insight" },
            groups.map((g, i) =>
              el("button", {
                type: "button",
                class: "chip",
                "aria-pressed": String(i === active),
                text: `${g.label} · ${fmt(g.ids.length)}`,
                onclick: () => {
                  active = i;
                  draw();
                },
              }),
            ),
          )
        : null;
    const caption = group.value ? el("p", { class: "plist__caption", text: `${group.value[0].toUpperCase()}${group.value.slice(1)}.` }) : null;
    const note = count < group.ids.length ? el("p", { class: "plist__caption", text: `${fmt(group.ids.length - count)} postings are not in the saved list.` }) : null;
    panel.replaceChildren(...[tabs, caption, list, more, note].filter(Boolean));
  }

  const total = new Set(groups.flatMap((g) => g.ids)).size;
  const label = `Show the ${fmt(total)} posting${total === 1 ? "" : "s"} behind this`;
  const button = el("button", {
    type: "button",
    class: "insight__toggle",
    "aria-expanded": "false",
    "aria-controls": panelId,
    text: label,
    onclick: () => {
      const open = panel.hidden;
      if (open) draw();
      panel.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
      button.textContent = open ? "Hide postings" : label;
    },
  });
  return el("div", {}, button, panel);
}

function renderPay(s) {
  const root = $("#pay-chart");
  if (!s.median || s.minimum === null || s.maximum === null) {
    $("#pay-sub").textContent = "";
    const text = s.postings_considered ? `Only ${fmt(s.disclosed || 0)} postings disclose pay, too few for a reliable range.` : "No matching postings, so pay was not measured.";
    root.replaceChildren(el("p", { class: "empty", text }));
    return;
  }
  const cur = s.currency;
  const extras = [];
  if (s.estimates_excluded) extras.push(`${fmt(s.estimates_excluded)} provider estimates excluded`);
  const converted = Object.keys(s.currency_converted_from || {});
  if (converted.length) extras.push(`converted from ${converted.join(", ")}`);
  $("#pay-sub").textContent = `Annualised ${cur} from ${fmt(s.disclosed)} of ${fmt(s.postings_considered)} postings that disclose pay${extras.length ? ` · ${extras.join(" · ")}` : ""}.`;

  const lo = s.minimum;
  const hi = s.maximum === lo ? lo + 1 : s.maximum;
  const pos = (v) => `${((v - lo) / (hi - lo)) * 100}%`;
  const span = el("div", { class: "range__span" });
  span.style.left = "0%";
  span.style.right = "0%";
  const iqr = el("div", { class: "range__iqr", tabindex: "0", "aria-label": `Middle 50%: ${money(s.p25, cur)} to ${money(s.p75, cur)}` });
  iqr.style.left = pos(s.p25);
  iqr.style.width = `calc(${pos(s.p75)} - ${pos(s.p25)})`;
  const mid = el("div", { class: "range__mid", tabindex: "0", "aria-label": `Median ${money(s.median, cur)}` });
  mid.style.left = pos(s.median);
  const hitLow = el("div", { class: "range__hit" });
  hitLow.style.left = "0";
  hitLow.style.width = pos(s.p25);
  const hitHigh = el("div", { class: "range__hit" });
  hitHigh.style.left = pos(s.p75);
  hitHigh.style.right = "0";
  attachTooltip(iqr, () => tip("Middle 50% of salaries", `${money(s.p25, cur)} – ${money(s.p75, cur)}`));
  attachTooltip(mid, () => tip("Median", money(s.median, cur)));
  attachTooltip(hitLow, () => tip("Lowest disclosed", money(s.minimum, cur)));
  attachTooltip(hitHigh, () => tip("Highest disclosed", money(s.maximum, cur)));

  root.replaceChildren(
    el(
      "div",
      { class: "range", role: "img", "aria-label": `Salary range ${money(s.minimum, cur)} to ${money(s.maximum, cur)}, median ${money(s.median, cur)}` },
      el("div", { class: "range__plot" }, el("div", { class: "range__axis" }), span, hitLow, hitHigh, iqr, mid),
      el("div", { class: "range__ticks" }, el("span", { text: moneyShort(s.minimum, cur) }), el("span", { text: moneyShort(s.maximum, cur) })),
    ),
    el(
      "div",
      { class: "range__legend" },
      el("span", {}, el("i", { class: "key key--line" }), "Full range"),
      el("span", {}, el("i", { class: "key key--box" }), "Middle 50%"),
      el("span", {}, el("i", { class: "key key--dot" }), "Median"),
    ),
    el(
      "dl",
      { class: "range__stats" },
      el("div", {}, el("dt", { text: "25th percentile" }), el("dd", { text: money(s.p25, cur) })),
      el("div", {}, el("dt", { text: "Median" }), el("dd", { text: money(s.median, cur) })),
      el("div", {}, el("dt", { text: "75th percentile" }), el("dd", { text: money(s.p75, cur) })),
    ),
  );
}

function renderFreshness(r, dated) {
  const root = $("#fresh-chart");
  const segments = [
    { key: "within_7_days", label: "Last 7 days", cls: "seg--1" },
    { key: "within_30_days", label: "8 to 30 days ago", cls: "seg--2" },
    { key: "older", label: "Older than 30 days", cls: "seg--3" },
    { key: "unknown", label: "No date given", cls: "seg--4" },
  ].map((s) => ({ ...s, value: r[s.key] || 0 }));
  const total = segments.reduce((a, s) => a + s.value, 0);
  if (!total) {
    $("#fresh-sub").textContent = "";
    root.replaceChildren(el("p", { class: "empty", text: "No posting dates were available." }));
    return;
  }
  $("#fresh-sub").textContent = dated ? `Newest ${relativeDate(r.newest)}. A high share of fresh postings means employers are hiring now.` : "";
  const bar = el("div", { class: "segbar", role: "img", "aria-label": segments.map((s) => `${s.label}: ${s.value}`).join(", ") });
  for (const s of segments.filter((x) => x.value)) {
    const seg = el("div", { class: `seg ${s.cls}`, tabindex: "0", "aria-label": `${s.label}: ${s.value} postings` });
    seg.style.flex = `${s.value} 1 0`;
    attachTooltip(seg, () => tip(s.label, `${fmt(s.value)} postings (${pct(share(s.value, total))})`));
    bar.append(seg);
  }
  const legend = el(
    "ul",
    { class: "seglegend" },
    segments
      .filter((s) => s.value)
      .map((s) => el("li", {}, el("span", { class: `swatch ${s.cls}` }), el("span", { text: s.label }), el("span", { class: "num", text: fmt(s.value) }), el("span", { class: "pct", text: pct(share(s.value, total)) }))),
  );
  root.replaceChildren(bar, legend);
}

function renderSkills(skills, withSkills, relevant) {
  const root = $("#skills-chart");
  const table = $("#skills-table");
  const toggle = $("#skills-table-toggle");
  if (!skills.length) {
    $("#skills-sub").textContent = "";
    root.replaceChildren(el("p", { class: "empty", text: "No specific skills were named in the posting snippets." }));
    table.replaceChildren();
    toggle.hidden = true;
    return;
  }
  toggle.hidden = false;
  $("#skills-sub").textContent = `Share of the ${fmt(withSkills)} postings (of ${fmt(relevant)}) that name at least one skill. Job boards return short snippets, so rarer skills are undercounted.`;
  const top = skills.slice(0, 10);
  root.replaceChildren(
    barList(top, {
      label: (s) => s.skill,
      value: (s) => s.share,
      valueText: (s) => pct(s.share),
      ariaLabel: "Most requested skills",
      tooltip: (s) => tip(s.skill, `${fmt(s.postings)} of ${fmt(withSkills)} postings (${pct(s.share)})`),
    }),
  );
  table.replaceChildren(
    el(
      "table",
      {},
      el("thead", {}, el("tr", {}, el("th", { text: "Skill" }), el("th", { class: "num", text: "Postings" }), el("th", { class: "num", text: "Share" }))),
      el("tbody", {}, skills.map((s) => el("tr", {}, el("td", { text: s.skill }), el("td", { class: "num", text: fmt(s.postings) }), el("td", { class: "num", text: pct(s.share) })))),
    ),
  );
  table.hidden = true;
  root.hidden = false;
  toggle.textContent = "Show table";
  toggle.setAttribute("aria-expanded", "false");
}

function bindSkillsToggle() {
  $("#skills-table-toggle").addEventListener("click", (e) => {
    const showTable = $("#skills-table").hidden;
    $("#skills-table").hidden = !showTable;
    $("#skills-chart").hidden = showTable;
    e.currentTarget.textContent = showTable ? "Show chart" : "Show table";
    e.currentTarget.setAttribute("aria-expanded", String(showTable));
  });
}

function renderEmployers(employers, base) {
  const root = $("#employers-chart");
  if (!employers.length) {
    $("#employers-sub").textContent = "";
    root.replaceChildren(el("p", { class: "empty", text: "Employer names were not available." }));
    return;
  }
  $("#employers-sub").textContent = "Number of relevant postings per employer. Staffing agencies can appear here.";
  root.replaceChildren(
    barList(employers.slice(0, 8), {
      label: (e) => e.name,
      value: (e) => e.postings,
      valueText: (e) => fmt(e.postings),
      ariaLabel: "Top hiring employers",
      tooltip: (e) => tip(e.name, `${fmt(e.postings)} postings (${pct(share(e.postings, base))} of the market)`),
    }),
  );
}

function renderNotes(n) {
  const parts = [];
  parts.push(
    el(
      "dl",
      { class: "notes__facts" },
      [
        ["Searches run", fmt(n.search_attempts)],
        ["Search broadened", n.broadened ? "Yes" : "No"],
        ["Postings fetched", fmt(n.postings_fetched)],
        ["Postings analysed", fmt(n.postings_analysed)],
        ["Job sources", (n.providers_used || []).map(displayName).join(", ") || "–"],
        ["Models used", (n.models_used || []).map((x) => x.split(":").pop()).join(", ") || "Rules only"],
      ].map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v }))),
    ),
  );
  if ((n.clarifications || []).length) {
    parts.push(
      el(
        "div",
        {},
        el("h4", { text: "Questions asked" }),
        el(
          "div",
          { class: "notes" },
          n.clarifications.map((c) => el("div", { class: "qa" }, c.questions.map((q) => el("span", { class: "muted", text: parseQuestion(q).prompt })), el("span", { class: "a", text: `Answer: ${c.answer}` }))),
        ),
      ),
    );
  }
  for (const [title, items] of [
    ["Assumptions", n.assumptions],
    ["Caveats", n.caveats],
  ]) {
    if ((items || []).length) parts.push(el("div", {}, el("h4", { text: title }), el("ul", {}, items.map((t) => el("li", { text: t })))));
  }
  $("#notes").replaceChildren(...parts);
}

function safeUrl(url) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

function renderEvidence(postings, currency) {
  $("#evidence-count").textContent = `The ${fmt(postings.length)} postings the brief is based on`;
  if (!postings.length) {
    $("#evidence").replaceChildren(el("p", { class: "empty", text: "No postings to show." }));
    return;
  }
  $("#evidence").replaceChildren(
    el(
      "table",
      {},
      el(
        "thead",
        {},
        el("tr", {}, el("th", { text: "Role" }), el("th", { text: "Employer" }), el("th", { text: "Location" }), el("th", { text: "Posted" }), el("th", { class: "num", text: "Pay / yr" }), el("th", { text: "Source" })),
      ),
      el(
        "tbody",
        {},
        postings.map((p) => {
          const url = safeUrl(p.url);
          return el(
            "tr",
            {},
            el("td", {}, url ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer nofollow", text: p.title }) : p.title),
            el("td", { text: p.company || "–" }),
            el("td", { text: p.location || "–" }),
            el("td", { text: shortDate(p.posted) || "–" }),
            el("td", { class: "num", text: p.annual_pay ? moneyShort(p.annual_pay, currency) : "–" }),
            el("td", { text: displayName(p.source) }),
          );
        }),
      ),
    ),
  );
}

function bindConfidenceHelp() {
  $("#confidence-help").addEventListener("click", (e) => {
    const legend = $("#confidence-legend");
    legend.hidden = !legend.hidden;
    e.currentTarget.setAttribute("aria-expanded", String(!legend.hidden));
  });
}

export function initBriefView() {
  bindSkillsToggle();
  bindConfidenceHelp();
}

export async function loadConfig() {
  try {
    const config = await getJSON("/api/config");
    confidenceRule = config.confidence || confidenceRule;
  } catch {
    /* keep defaults */
  }
}
