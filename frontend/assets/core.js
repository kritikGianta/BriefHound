// Shared helpers for every BriefHound page. Plain ES module, no build step.
// All server data is inserted with textContent / DOM nodes, never innerHTML, so the strict CSP
// (no inline scripts or styles) holds and job-board text cannot inject markup.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// ---------------------------------------------------------------------------------------------
// Formatting

export const nf = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
export const fmt = (n) => (n === null || n === undefined ? "–" : nf.format(n));
export const money = (n, cur) => (n === null || n === undefined ? "–" : `${cur || ""} ${nf.format(n)}`.trim());
export const moneyShort = (n, cur) => `${cur || ""} ${compact.format(n)}`.trim();
export const pct = (x) => (x === null || x === undefined ? "–" : `${Math.round(x * 100)}%`);
export const share = (part, whole) => (whole ? part / whole : 0);

// "adzuna" -> "Adzuna"; text that already has capitals is left alone.
export const displayName = (text) => (text && text === text.toLowerCase() ? text.replace(/(^|\s)(\S)/g, (_, s, c) => s + c.toUpperCase()) : text || "");
export const briefTitle = (role, location) => [role, location].filter(Boolean).map(displayName).join(" · ");

export function relativeDate(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

// ---------------------------------------------------------------------------------------------
// Anonymous identity: a random id kept in localStorage; it keys the agent's memory and history.

function userId() {
  const KEY = "briefhound:user";
  let id = localStorage.getItem(KEY);
  if (!id || !/^[A-Za-z0-9_-]{1,64}$/.test(id)) {
    id = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2)).replace(/[^A-Za-z0-9_-]/g, "");
    localStorage.setItem(KEY, id);
  }
  return id;
}
export const USER = userId();
export const RUN_KEY = "briefhound:run";
export const ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

// ---------------------------------------------------------------------------------------------
// Tooltip and toast

export function attachTooltip(node, content) {
  const tooltip = $("#tooltip");
  const show = (x, y) => {
    tooltip.replaceChildren(...content());
    tooltip.hidden = false;
    const pad = 12;
    const { width, height } = tooltip.getBoundingClientRect();
    const left = Math.min(Math.max(pad, x - width / 2), window.innerWidth - width - pad);
    const top = y - height - 14 < pad ? y + 18 : y - height - 14;
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
  };
  node.addEventListener("mousemove", (e) => show(e.clientX, e.clientY));
  node.addEventListener("mouseleave", () => (tooltip.hidden = true));
  node.addEventListener("focus", () => {
    const r = node.getBoundingClientRect();
    show(r.left + r.width / 2, r.top);
  });
  node.addEventListener("blur", () => (tooltip.hidden = true));
}
export const tip = (title, ...lines) => [el("strong", { text: title }), ...lines.map((l) => el("div", { text: l }))];

let toastTimer;
export function toast(message) {
  const node = $("#toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (node.hidden = true), 2600);
}

// ---------------------------------------------------------------------------------------------
// API

export async function apiError(response) {
  try {
    const body = await response.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail) && body.detail[0]?.msg) return body.detail[0].msg.replace(/^Value error, /, "");
  } catch {
    /* not JSON */
  }
  return `Request failed (${response.status})`;
}

export async function getJSON(url) {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(await apiError(response));
  return response.json();
}

// Questions may end with suggested options in brackets: "Which city? [Austin, Dallas]".
export function parseQuestion(text) {
  const match = /^(.*?)\s*\[([^\]]+)\]\s*$/.exec(text);
  if (!match) return { prompt: text, options: [] };
  return { prompt: match[1], options: match[2].split(",").map((s) => s.trim()).filter(Boolean).slice(0, 5) };
}

export const OUTLOOK_CLASS = { Favourable: "outlook--good", Competitive: "outlook--warn", "Hard to fill": "outlook--bad" };

export function barList(rows, { label, value, valueText, tooltip: tipFor, ariaLabel }) {
  const max = Math.max(...rows.map(value), 1);
  return el(
    "div",
    { class: "bars", role: "list", "aria-label": ariaLabel },
    rows.map((row) => {
      const fill = el("div", { class: "bar__fill" });
      fill.style.width = `${(value(row) / max) * 100}%`;
      const item = el(
        "div",
        { class: "bar", role: "listitem", tabindex: "0" },
        el("span", { class: "bar__label", text: label(row), title: label(row) }),
        el("div", { class: "bar__track" }, fill),
        el("span", { class: "bar__value", text: valueText(row) }),
      );
      attachTooltip(item, () => tipFor(row));
      return item;
    }),
  );
}

// Footer status pill on every page; returns the health payload (or null) for page-specific use.
export async function loadHealth() {
  const pill = $("#footer-status");
  try {
    const health = await getJSON("/api/health");
    if (pill && health.configured === false) {
      pill.className = "status-pill is-warn";
      $("span", pill).textContent = "Setup needed: API keys missing";
    } else if (pill) {
      pill.className = "status-pill is-ok";
      $("span", pill).textContent = "All systems operational";
    }
    return health;
  } catch {
    if (pill) {
      pill.className = "status-pill is-down";
      $("span", pill).textContent = "Service unreachable";
    }
    return null;
  }
}
