import { shiftDay, todayKey } from "./task-model.js";

const choices = {
  page: ["tasks", "import", "settings", "review"],
  scope: ["all", "near", "done", "trash"],
  view: ["list", "calendar"],
  mode: ["month", "week"],
  pane: ["day", "undated"],
};
const choice = (key, value, fallback) => choices[key].includes(value) ? value : fallback;
const date = (value, fallback) => shiftDay(value, 0) || fallback;

// Only navigation belongs in the URL; task filters and private drafts stay in memory.
export function readNavigation(params, { today = todayKey(), preferences = {} } = {}) {
  return {
    page: choice("page", params.get("page"), "tasks"),
    scope: choice("scope", params.get("scope"), "all"),
    view: choice("view", params.get("view"), choice("view", preferences?.view, "list")),
    mode: choice("mode", params.get("mode"), choice("mode", preferences?.mode, "month")),
    anchor: date(params.get("anchor"), today),
    selectedDate: date(params.get("date"), today),
    importSource: ["public", "history", "mail"].includes(params.get("importSource")) ? params.get("importSource") : "teaching",
    pane: choice("pane", params.get("pane"), "day"),
  };
}

export function navigationURL(href, navigation) {
  const url = new URL(href);
  for (const key of Object.keys(choices)) url.searchParams.set(key, navigation[key]);
  url.searchParams.set("anchor", navigation.anchor);
  url.searchParams.set("date", navigation.selectedDate);
  url.searchParams.delete("activity");
  if (navigation.importSource !== "teaching") url.searchParams.set("importSource", navigation.importSource);
  else url.searchParams.delete("importSource");
  return url;
}
