import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import "fake-indexeddb/auto";
import { Element, Surface } from "./dom.js";
import { createServer } from "./fetch.js";

const shell = readFileSync(new URL("../../index.html", import.meta.url), "utf8").split("<body>")[1].split("<script")[0];
let instance = 0;
export const settle = () => new Promise(setImmediate);

function install(values) {
  const originals = new Map();
  for (const [name, value] of Object.entries(values)) {
    originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  return () => {
    for (const [name, previous] of originals) {
      if (previous) Object.defineProperty(globalThis, name, previous);
      else delete globalThis[name];
    }
  };
}

// One app per serial node:test case. As in app-date, the query reloads the
// controller. Use the real store's reset path to clear its cached session.
export async function loadApp(t, {
  server = createServer(), url = "/", now = "2026-12-11T12:00:00+08:00", width = 1024,
} = {}) {
  t.mock.timers.enable({ apis: ["Date", "setTimeout", "setInterval"], now: new Date(now) });
  const win = new Surface(), doc = new Element("document");
  doc.documentElement = new Element("html");
  doc.append(doc.documentElement);
  doc.body = new Element("body");
  doc.documentElement.append(doc.body);
  doc.body.innerHTML = shell;
  let active = doc.body;
  Object.defineProperty(doc, "activeElement", {
    get: () => active.isConnected ? active : doc.body,
    set: node => { active = node; },
  });
  doc.getElementById = id => doc.querySelector("#" + id);
  doc.createElement = tag => new Element(tag);
  doc.visibilityState = "visible";
  win.innerWidth = width;
  win.scrollTo = () => {};
  const start = new URL(url, "http://synthetic.test/");
  const entries = [start.href], storage = new Map();
  let position = 0;
  const restore = install({
    document: doc, window: win, location: start, fetch: server.fetch,
    localStorage: {
      getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
    history: {
      replaceState(_, title, href) { location = new URL(href, location); entries[position] = location.href; },
      pushState(_, title, href) { location = new URL(href, location); entries.splice(++position, Infinity, location.href); },
      async go(delta) { location = new URL(entries[position += delta]); await win.emit("popstate"); await settle(); },
    },
    matchMedia: query => ({
      matches: query.includes("reduced-motion") || width <= Number(query.match(/max-width:\s*(\d+)/)?.[1]),
      addEventListener() {},
    }),
    CSS: { escape: value => String(value).replace(/["\\]/g, "\\$&") },
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options?.detail; } },
    requestAnimationFrame: fn => queueMicrotask(() => fn(Date.now())),
    FormData: class extends FormData {
      constructor(form) {
        super();
        for (const field of form?.querySelectorAll("input,textarea,select") || []) {
          if (!field.name || field.disabled || ["checkbox", "radio"].includes(field.type) && !field.checked) continue;
          this.append(field.name, field.value);
        }
      }
    },
  });

  let store;
  t.after(async () => {
    try {
      if (store?.session.user) {
        // A deliberately failed save leaves a draft in the fake journal.
        // Clear it with a clean fixture, without consuming any more test routes.
        globalThis.fetch = createServer({ ...server.workspace, taskWriteOwner: store.session.user.id }).fetch;
        try { await store.flushStore(); }
        catch { await store.reloadStore(); }
        await store.logout();
      }
      await settle();
      assert.deepEqual(server.unexpected, [], "Register all requests, including background reads");
    } finally { restore(); }
  });
  store = await import("../../src/team-store.js");
  const ready = new Promise(resolve => {
    win.addEventListener("niuma:session-ready", resolve, { once: true });
    // Initial 401 and unavailable workspaces report sync without session-ready.
    win.addEventListener("niuma:sync", () => {
      if (!store.session.user || store.session.sync === "error") resolve();
    }, { once: true });
    if (start.searchParams.get("demo") === "1") resolve();
  });
  await import("../../src/app.js?harness=" + ++instance);
  await ready;
  await settle();

  const get = selector => {
    const node = typeof selector === "string" ? doc.querySelector(selector) : selector;
    assert.ok(node?.isConnected, "Missing control: " + selector);
    return node;
  };
  async function interact(type, selector, value) {
    const node = get(selector);
    assert.ok(!node.disabled && !node.closest("[hidden]") && node.closest("dialog")?.open !== false,
      "Disabled or hidden control: " + selector);
    node.focus();
    if (node.type === "file") node.files = [value];
    else if (node.type === "radio") {
      for (const other of doc.querySelectorAll('[name="' + node.name + '"]')) other.checked = other === node;
    } else if (node.type === "checkbox") node.checked = value ?? !node.checked;
    else if (value !== undefined) node.value = value;
    if (type === "change" && ["radio", "checkbox"].includes(node.type)) await node.emit("input");
    await node.emit(type);
    await settle(); // listeners also start fire-and-forget work
  }
  return {
    server, store, doc, win, get, settle, app: get("#app"), drawer: get("#task-drawer"), dialog: get("#dialog"),
    click: selector => interact("click", selector),
    submit: selector => interact("submit", selector),
    input: (selector, value) => interact("input", selector, value),
    change: (selector, value) => interact("change", selector, value),
    async revision() { await win.emit("niuma:task-revision"); await settle(); },
  };
}
