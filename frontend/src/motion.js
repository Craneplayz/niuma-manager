// Small, interruptible motion helpers. Every effect is skipped when the user
// asks the system for reduced motion, and none of them hold app state.

export function reducedMotion() {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// Animate only a non-interactive tick: the original row can disappear immediately.
export function playCompletion(row, checkIcon) {
  if (reducedMotion() || typeof row.animate !== "function") return;
  const mark = row.querySelector(".task-complete-mark");
  if (!mark) return;
  const { left, top, width, height } = mark.getBoundingClientRect();
  const tick = document.createElement("span");
  tick.className = "completion-tick";
  tick.innerHTML = checkIcon;
  tick.setAttribute("aria-hidden", "true");
  Object.assign(tick.style, { left: `${left}px`, top: `${top}px`, width: `${width}px`, height: `${height}px` });
  document.body.append(tick);
  const animation = tick.animate([{ transform: "scale(1)" }, { transform: "translateY(-12px) scale(1.2)", opacity: 0 }],
    { duration: 260, easing: "ease-out" });
  animation.onfinish = animation.oncancel = () => tick.remove();
}

// Records where each task row sits so the next render can glide the rows
// that stay into their new places instead of jumping.
export function snapshotRows(root = document) {
  const rects = new Map();
  if (reducedMotion()) return rects;
  for (const row of root.querySelectorAll("#task-results .task-row[data-task-id]"))
    rects.set(row.dataset.taskId, row.getBoundingClientRect().top);
  return rects;
}

export function glideRows(before, root = document) {
  if (!before?.size || reducedMotion()) return;
  for (const row of root.querySelectorAll("#task-results .task-row[data-task-id]")) {
    if (typeof row.animate !== "function") return;
    const top = before.get(row.dataset.taskId);
    if (top == null) {
      row.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 180, easing: "ease-out" });
      continue;
    }
    const dy = top - row.getBoundingClientRect().top;
    if (Math.abs(dy) < 1) continue;
    row.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: 260, easing: "cubic-bezier(.2, .8, .2, 1)" });
  }
}

// A short settle-in when the main area shows another page or its first data.
export function enterPage(frame) {
  if (!frame || reducedMotion() || typeof frame.animate !== "function") return;
  frame.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: "cubic-bezier(.2, .8, .2, 1)" });
}
