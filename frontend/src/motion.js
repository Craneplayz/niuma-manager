// Small, interruptible motion helpers. Every effect is skipped when the user
// asks the system for reduced motion, and none of them hold app state.

export function reducedMotion() {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// Plays the "ticked off" beat on a task row before it is saved: the circle
// fills, the tick draws itself and the title is struck through.
// It resolves when the strike-through finishes; the timer is only a fallback,
// because page timers can be paused or throttled while CSS animations still run.
export function playCompletion(row, checkIcon, fallback = 600) {
  if (!row || typeof row.animate !== "function" || reducedMotion()) return Promise.resolve();
  const mark = row.querySelector(".task-complete-mark");
  if (mark && !mark.firstElementChild) mark.innerHTML = checkIcon;
  return new Promise((resolve) => {
    const title = row.querySelector(".task-title");
    const done = () => {
      clearTimeout(timer);
      title?.removeEventListener("animationend", end);
      resolve();
    };
    const end = (event) => event.animationName === "complete-strike" && done();
    const timer = setTimeout(done, fallback);
    title?.addEventListener("animationend", end);
    row.classList.add("is-completing");
  });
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
