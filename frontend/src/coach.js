// Coach marks: dim the page, light up one real entry and explain it in a card,
// one step at a time. A "click" step waits for the user to press the lit
// entry themself (the click goes through to the app), so they learn the path
// by walking it; "next" and "done" steps are read-only and continue from the
// card. Re-resolve the target after the app renders or the layout changes.
//
// step: { target: () => selector, kind: "click" | "next" | "done",
//         title, body, hint?, until?, cancelWhen? }
// A click step with `until` lets the user work freely inside the lit area
// (pick an option, tick a box) and moves on only once until() turns true.

const PAD = 6;
const GAP = 14;

export function createCoach({ escapeHtml: esc, mascot = "", onEnd = () => {} }) {
  let root = null, steps = [], buildTour = null, entryTarget = null, index = 0, frame = 0, lastRect = null, waiting = 0, invoker = null, permitted = null;

  let mutations, sizes, observedTarget;

  const active = () => Boolean(root);
  const current = () => steps[index];
  const targetOf = step => {
    const selector = step?.target();
    if (!selector) return null;
    const node = [...document.querySelectorAll(selector)].find(el => el.getClientRects().length);
    return node || null;
  };

  function markup(step) {
    const count = steps.length > 1 ? `<span class="coach-count">${index + 1} / ${steps.length}</span>` : "";
    const primary = step.kind === "click"
      ? `<p class="coach-hint">${esc(step.hint || "点一下高亮的位置继续")}</p>`
      : `<button type="button" class="btn primary coach-next" data-coach="next">${step.kind === "done" ? "知道了" : "下一步"}</button>`;
    return `<div class="coach-spot" aria-hidden="true"></div>
      <div class="coach-block" data-coach-block="top"></div><div class="coach-block" data-coach-block="right"></div>
      <div class="coach-block" data-coach-block="bottom"></div><div class="coach-block" data-coach-block="left"></div>
      <section class="coach-card" role="dialog"${step.kind === "click" ? "" : ' aria-modal="true"'} aria-labelledby="coach-title" aria-describedby="coach-body" tabindex="-1">
        ${mascot ? `<img class="coach-mascot" src="${esc(mascot)}" width="104" height="56" alt="" aria-hidden="true" decoding="async">` : ""}
        <header>${count}<button type="button" class="coach-skip" data-coach="skip">跳过</button></header>
        <h2 id="coach-title">${esc(step.title)}</h2>
        <p id="coach-body">${esc(step.body)}</p>
        <div class="coach-actions">${primary}</div>
      </section>`;
  }

  function show() {
    const step = current();
    root.dataset.kind = step.kind;
    root.innerHTML = markup(step);
    sizes.disconnect();
    observedTarget = null;
    sizes.observe(root.querySelector(".coach-card"));
    lastRect = null;
    const target = targetOf(step);
    entryTarget = step.responsive ? target : null;
    permitted = step.kind === "click" ? step : null;
    // Centre the target so a fixed bar (the phone's tab bar) cannot cover it; skip when it is already in view.
    if (target) {
      const rect = target.getBoundingClientRect(), bar = document.querySelector(".tab-bar")?.getBoundingClientRect();
      const bottom = bar && bar.height && getComputedStyle(document.querySelector(".tab-bar")).display !== "none" ? bar.top : innerHeight;
      if (rect.top < 0 || rect.bottom > bottom - 8) target.scrollIntoView({ block: "center", inline: "nearest" });
    }
    place();
    root.querySelector(".coach-card").classList.add("is-entering");
    (root.querySelector(".coach-next") || root.querySelector(".coach-card")).focus({ preventScroll: true });
  }

  function place() {
    if (!root) return;
    const target = targetOf(current());
    if (target !== observedTarget) {
      if (observedTarget) sizes.unobserve(observedTarget);
      observedTarget = target;
      if (target) sizes.observe(target);
    }
    const rect = target?.getBoundingClientRect() || lastRect;
    const vw = innerWidth, vh = innerHeight;
    const spot = root.querySelector(".coach-spot"), card = root.querySelector(".coach-card");
    if (!rect) { spot.hidden = true; card.style.left = `${Math.max(12, (vw - card.offsetWidth) / 2)}px`; card.style.top = `${Math.max(12, (vh - card.offsetHeight) / 2)}px`; return; }
    lastRect = rect;
    const box = { left: rect.left - PAD, top: rect.top - PAD, width: rect.width + PAD * 2, height: rect.height + PAD * 2 };
    box.right = box.left + box.width; box.bottom = box.top + box.height;
    spot.hidden = false;
    Object.assign(spot.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px` });
    // Only a click step leaves the lit entry reachable; the rest of the page is covered.
    const open = current().kind === "click";
    const blocks = {
      top: [0, 0, vw, open ? box.top : vh],
      bottom: [0, box.bottom, vw, open ? vh - box.bottom : 0],
      left: [0, box.top, open ? box.left : 0, box.height],
      right: [box.right, box.top, open ? vw - box.right : 0, box.height],
    };
    for (const [side, [x, y, w, h]] of Object.entries(blocks)) {
      Object.assign(root.querySelector(`[data-coach-block="${side}"]`).style, { left: `${x}px`, top: `${y}px`, width: `${Math.max(0, w)}px`, height: `${Math.max(0, h)}px` });
    }
    const cw = card.offsetWidth, ch = card.offsetHeight, mascotRoom = card.querySelector(".coach-mascot") ? 44 : 0;
    let left, top;
    if (box.right + GAP + cw <= vw - 12 && box.left < vw / 3) { left = box.right + GAP; top = box.top + box.height / 2 - ch / 2; }
    else if (box.bottom + GAP + mascotRoom + ch <= vh - 12) { left = box.left + box.width / 2 - cw / 2; top = box.bottom + GAP + mascotRoom; }
    else { left = box.left + box.width / 2 - cw / 2; top = box.top - GAP - ch; }
    left = Math.min(Math.max(12, left), vw - cw - 12);
    top = Math.min(Math.max(12 + mascotRoom, top), vh - ch - 12);
    card.style.left = `${left}px`; card.style.top = `${top}px`;
  }

  function settleClickStep() {
    if (permitted?.until?.()) { advance(); return true; }
    if (permitted?.cancelWhen?.(targetOf(permitted))) { end(false); return true; }
    return false;
  }

  // Coalesce renders and movement. An idle tour needs no animation-frame loop.
  function refresh() {
    if (!root || frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (!root || waiting) return;
      if (settleClickStep()) return;
      place();
    });
  }

  function advance() {
    if (waiting) return;
    if (index >= steps.length - 1) return end(true);
    index++;
    permitted = null;
    // The next entry may only exist after the app has rendered the new page.
    const started = performance.now();
    const wait = () => {
      if (!root) return;
      if (targetOf(current())) {
        waiting = 0;
        return show();
      }
      if (performance.now() - started > 3000) return end(false);
      waiting = requestAnimationFrame(wait);
    };
    root.querySelector(".coach-card")?.classList.add("is-leaving");
    waiting = requestAnimationFrame(wait);
  }

  function onClick(event) {
    if (!root) return;
    const control = event.target.closest?.("[data-coach]");
    if (control && root.contains(control)) {
      event.preventDefault();
      if (control.dataset.coach === "skip") return end(false);
      return advance();
    }
    if (event.target.closest?.(".coach-block")) {
      event.preventDefault();
      event.stopPropagation();
      const card = root.querySelector(".coach-card");
      card.classList.remove("is-nudged"); void card.offsetWidth; card.classList.add("is-nudged");
      return;
    }
    if (permitted && targetOf(permitted)?.contains(event.target)) {
      // The app can change an action before the next animation frame.
      if (settleClickStep()) {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      if (permitted.until) return;
      permitted = null;
      const visit = root;
      setTimeout(() => { if (root === visit) advance(); }, 0);
      return;
    }
    event.preventDefault();
    event.stopPropagation();
  }
  function onKey(event) {
    if (!root || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === "Escape") {
      event.preventDefault(); event.stopImmediatePropagation(); end(false);
      return;
    }
    if (event.key !== "Tab") return;
    const allowed = [...root.querySelectorAll("[data-coach]")];
    const target = targetOf(permitted);
    if (permitted?.until) allowed.push(...[...(target?.querySelectorAll("button,select,input,a[href]") || [])].filter(el => !el.disabled && el.getClientRects().length));
    else if (target?.tabIndex >= 0 && !target.disabled) allowed.push(target);
    const position = allowed.indexOf(document.activeElement);
    const next = position < 0 ? (event.shiftKey ? allowed.length - 1 : 0) :
      (position + (event.shiftKey ? -1 : 1) + allowed.length) % allowed.length;
    event.preventDefault(); event.stopImmediatePropagation();
    allowed[next]?.focus({ preventScroll: true });
  }

  function start(build) {
    const tour = build();
    if (!tour?.length) return;
    end(false, true);
    invoker = document.activeElement;
    steps = tour; index = 0; buildTour = build;
    root = document.createElement("div");
    root.className = "coach";
    document.body.append(root);
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKey, true);
    mutations = new MutationObserver(refresh);
    // Observe the application, never the coach's own positioning writes.
    mutations.observe(document.querySelector("#app"), { childList: true, subtree: true, attributes: true, characterData: true });
    sizes = new ResizeObserver(refresh);
    window.addEventListener("resize", refresh);
    document.addEventListener("scroll", refresh, true);
    document.addEventListener("transitionend", refresh, true);
    show();
  }

  function end(finished = false, silent = false) {
    if (!root) return;
    cancelAnimationFrame(frame); cancelAnimationFrame(waiting);
    frame = waiting = 0;
    mutations.disconnect();
    sizes.disconnect();
    observedTarget = mutations = sizes = null;
    window.removeEventListener("resize", refresh);
    document.removeEventListener("scroll", refresh, true);
    document.removeEventListener("transitionend", refresh, true);
    document.removeEventListener("click", onClick, true);
    document.removeEventListener("keydown", onKey, true);
    const focused = document.activeElement;
    const focusWasInTour = root.contains(focused) || targetOf(permitted)?.contains(focused);
    root.remove();
    root = null;
    if (!silent && (focusWasInTour || document.activeElement === document.body)) {
      if (invoker?.isConnected && invoker.getClientRects().length) invoker.focus({ preventScroll: true });
      else {
        const heading = document.querySelector("main h1, .settings-page h1");
        if (heading) { heading.tabIndex = -1; heading.focus({ preventScroll: true }); }
      }
    }
    invoker = permitted = entryTarget = buildTour = null;
    if (!silent) onEnd({ finished });
  }

  function retarget() {
    if (!root) return;
    const was = current();
    steps = buildTour();
    refresh();
    if (!was.responsive || permitted !== was) return;
    // Keep the current step and its card; only refresh layout-dependent state.
    permitted = current();
    root.querySelector("#coach-body").textContent = permitted.body;
    lastRect = null;
    const focused = document.activeElement;
    const moveFocus = entryTarget?.contains(focused) || focused === document.body;
    entryTarget = targetOf(permitted);
    if (moveFocus) (entryTarget || root.querySelector(".coach-card")).focus({ preventScroll: true });
  }

  return { start, retarget, refresh, end: () => end(false), active, step: () => (root ? { index, kind: current().kind } : null) };
}
