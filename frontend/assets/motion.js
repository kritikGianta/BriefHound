// Motion layer: GSAP + ScrollTrigger, self-hosted in /assets/vendor/gsap (loaded with `defer`
// before the page modules). Scrolling stays native; only elements animate.
//
// Safety rules, so motion can never hide content or get in the way:
// - Progressive enhancement: the HTML is fully visible. Elements are hidden only here, at runtime,
//   right before their reveal is registered. If GSAP fails to load, every export is a no-op.
// - prefers-reduced-motion: reduce (e.g. Windows "Animation effects" off) gets plain opacity fades
//   only: nothing slides, scales, grows or moves with scroll. gsap.matchMedia rebuilds everything if
//   the setting changes while the page is open.
// - Opacity only, never visibility, so hidden-until-revealed elements stay keyboard focusable;
//   focusing one scrolls it into view, which triggers its reveal.
// - Inline styles are set through the CSSOM, which the CSP allows (no style attributes in markup).

const { gsap, ScrollTrigger } = window;
const ready = Boolean(gsap && ScrollTrigger);
if (ready) {
  gsap.registerPlugin(ScrollTrigger);
  document.documentElement.classList.add("has-motion"); // CSS fallback animations step aside
}

const EASE = "power3.out";
const CLEAR = "opacity,transform";
const reducedQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
const moving = () => !reducedQuery.matches;
const MOTION_KEYS = ["x", "y", "yPercent", "scale", "scaleX"];
// Under reduced motion keep only the fade: drop every positional or scaling property.
const still = (vars) => (moving() ? vars : Object.fromEntries(Object.entries(vars).filter(([k]) => !MOTION_KEYS.includes(k))));

// Reveal elements as they scroll into view, in small staggered batches.
function reveal(targets, { y = 28, scale, stagger = 0.08, start = "top 90%" } = {}) {
  if (!moving()) {
    y = 0;
    scale = undefined;
  }
  const nodes = gsap.utils.toArray(targets);
  if (!nodes.length) return;
  // Animate back to each element's designed opacity (some are styled below 1), so clearing the
  // inline style at the end causes no jump.
  const finalOpacity = new Map(nodes.map((n) => [n, parseFloat(getComputedStyle(n).opacity) || 1]));
  // No will-change up front: promoting every waiting element at once overloaded the GPU and caused
  // the worst stalls in testing. GSAP promotes each element only while it animates.
  gsap.set(nodes, { opacity: 0, y, ...(scale ? { scale } : {}) });
  ScrollTrigger.batch(nodes, {
    start,
    once: true,
    onEnter: (batch) =>
      gsap.to(batch, { opacity: (_, n) => finalOpacity.get(n), y: 0, scale: 1, duration: 0.8, ease: EASE, stagger, overwrite: true, clearProps: CLEAR }),
  });
}

// Grow bars from their left edge when they scroll into view (skipped under reduced motion).
function grow(targets, { start = "top 95%", stagger = 0.04 } = {}) {
  if (!moving()) return;
  const nodes = gsap.utils.toArray(targets);
  if (!nodes.length) return;
  gsap.set(nodes, { scaleX: 0, transformOrigin: "left center" });
  ScrollTrigger.batch(nodes, {
    start,
    once: true,
    onEnter: (batch) => gsap.to(batch, { scaleX: 1, duration: 0.9, ease: "power2.out", stagger, overwrite: true, clearProps: "transform" }),
  });
}

// Content that loads after the first paint (samples, history, a brief) moves sections down, so the
// stored trigger positions are refreshed whenever the page height changes.
let refreshTimer;
function watchLayout() {
  if (!("ResizeObserver" in window)) return;
  let lastHeight = 0;
  new ResizeObserver(([entry]) => {
    const height = Math.round(entry.contentRect.height);
    if (height === lastHeight) return;
    lastHeight = height;
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => ScrollTrigger.refresh(), 150);
  }).observe(document.body);
}

// ---------------------------------------------------------------------------------------------
// Landing page

export function initLandingMotion() {
  if (!ready) return;
  watchLayout();
  // Both branches run the same setup; still() and reveal() drop the movement under reduced motion.
  gsap.matchMedia().add({ full: "(prefers-reduced-motion: no-preference)", reduced: "(prefers-reduced-motion: reduce)" }, (context) => {
    const { full } = context.conditions;
    const intro = gsap.timeline({ defaults: { ease: EASE, duration: 0.8, clearProps: CLEAR } });
    intro
      .from(".announce", still({ opacity: 0, y: 12 }))
      .from(".hero__title .line", still({ opacity: 0, y: 40, stagger: 0.12 }), "-=0.55")
      .from(".hero__title .inline-chip", still({ opacity: 0, scale: 0.6, stagger: 0.08, duration: 0.6, ease: "back.out(1.8)" }), "-=0.55")
      .from([".hero__lead", ".hero__ctas", ".hero__fine"], still({ opacity: 0, y: 16, stagger: 0.08 }), "-=0.45")
      .from(".showcase", still({ opacity: 0, y: 60, duration: 1 }), "-=0.5");

    reveal(".logos__title, .logos__grid li", { y: 12, stagger: 0.03 });
    reveal("#how h2, .acc__item, .split__note", { stagger: 0.07 });
    reveal(".visual", { y: 40 });
    reveal(".section .intro", { y: 32 });
    reveal("#samples .tabs, #samples .tabs__caption, #samples .stage", { y: 40, stagger: 0.1 });
    reveal(".person-card", { y: 48, stagger: 0.1 });
    reveal(".tile-card", { y: 40, stagger: 0.08 });
    reveal(".hub-card", { y: 40 });
    reveal(".integrations li", { y: 16, stagger: 0.04 });
    reveal(".faq__item", { y: 16, stagger: 0.05 });
    reveal(".cta__card", { y: 40, scale: 0.96 });

    if (!full) return; // scroll-linked movement is motion; skip it entirely
    // Two gentle scroll-linked effects. Both animate transforms only (composited, no repaint), and
    // scrub: 0.6 eases toward the scroll position so stepped mouse wheels glide instead of jump.
    gsap.fromTo(
      ".cta__bg",
      { yPercent: -8 },
      { yPercent: 8, ease: "none", force3D: true, scrollTrigger: { trigger: ".cta__card", start: "top bottom", end: "bottom top", scrub: 0.6 } },
    );
    gsap.from(".footer__giant", { yPercent: 35, ease: "none", force3D: true, scrollTrigger: { trigger: ".footer__giant", start: "top bottom", end: "bottom bottom", scrub: 0.6 } });
  });
}

// A panel that was just shown (accordion visual, sample preview): fade it in and grow its bars.
export function panelIn(node) {
  if (!ready || !node) return;
  gsap.from(node, still({ opacity: 0, y: 12, duration: 0.5, ease: EASE, clearProps: CLEAR }));
  const bars = node.querySelectorAll(".vp__bars i, .bar__fill");
  if (bars.length && moving()) gsap.from(bars, { scaleX: 0, transformOrigin: "left center", duration: 0.8, ease: "power2.out", stagger: 0.05, delay: 0.1, clearProps: "transform" });
  const bubbles = node.querySelectorAll(".bubble, .vp__list li");
  if (bubbles.length) gsap.from(bubbles, still({ opacity: 0, y: 8, duration: 0.4, ease: EASE, stagger: 0.08, delay: 0.1, clearProps: CLEAR }));
}

// ---------------------------------------------------------------------------------------------
// Briefs page

export function initBriefsMotion() {
  if (!ready) return;
  watchLayout();
}

export function historyIn() {
  if (!ready) return;
  gsap.from(".history__item", still({ opacity: 0, x: -10, duration: 0.5, ease: EASE, stagger: 0.04, clearProps: CLEAR }));
}

let briefContext;
// Called after every renderBrief: reverts the previous brief's triggers, then animates the new one.
export function briefIn() {
  if (!ready) return;
  briefContext?.revert();
  briefContext = gsap.context(() => {
    gsap.from(".brief-head > *", still({ opacity: 0, y: 16, duration: 0.6, ease: EASE, stagger: 0.08, clearProps: CLEAR }));
    reveal(".tray > .outlook, .tray .tile, .tray > .grid-2 > .card, .tray > details", { y: 24, stagger: 0.06, start: "top 96%" });
    grow(".tray .bar__fill, .tray .segbar");
  });
}
