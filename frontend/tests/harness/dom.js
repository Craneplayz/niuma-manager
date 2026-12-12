// Like app-date.test.js, run the real listeners in Node. Only parse the app's
// own, well-formed markup. No styles, layout, browser defaults or scripts.
export class Surface {
  listeners = new Map();
  addEventListener(type, fn, options = {}) {
    const entries = this.listeners.get(type) || [];
    entries.push({ fn, once: options.once });
    this.listeners.set(type, entries);
  }
  removeEventListener(type, fn) {
    this.listeners.set(type, (this.listeners.get(type) || []).filter(item => item.fn !== fn));
  }
  dispatchEvent(event) {
    event.target ??= this;
    const pending = [];
    for (let at = this; at; at = at.parentNode) {
      event.currentTarget = at;
      if (at["on" + event.type]) pending.push(at["on" + event.type](event));
      for (const { fn, once } of at.listeners.get(event.type) || []) {
        if (once) at.removeEventListener(event.type, fn);
        pending.push(fn.call(at, event));
        if (event.immediate) break;
      }
      if (!event.bubbles || event.stopped) break;
    }
    event.done = Promise.all(pending);
    return !event.defaultPrevented;
  }
  async emit(type, values = {}) {
    const event = {
      type, bubbles: true, ...values,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this.stopped = true; },
      stopImmediatePropagation() { this.stopped = this.immediate = true; },
    };
    this.dispatchEvent(event);
    await event.done;
    return event;
  }
}

const entities = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" };
const decode = text => text.replace(/&(?:amp|lt|gt|quot|#39);/g, key => entities[key]);
const voidTags = new Set(["BR", "IMG", "INPUT", "HR", "SOURCE", "WBR"]);
const dataKey = name => name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());

function parse(root, html) {
  let parent = root;
  for (const [part] of html.matchAll(/<!--[\s\S]*?-->|<\/?[\w-]+(?:[^>"']|"[^"]*"|'[^']*')*>|[^<]+/g)) {
    if (part.startsWith("<!--")) continue;
    if (part.startsWith("</")) {
      // The course datalist omits optional option end tags.
      const tag = part.slice(2, -1).toUpperCase();
      while (parent !== root && parent.tagName !== tag) parent = parent.parentNode;
      if (parent !== root) parent = parent.parentNode;
      continue;
    }
    if (!part.startsWith("<")) { parent.append(new Element("#text", part)); continue; }
    const tag = part.match(/^<([\w-]+)/)[1];
    if (tag === "option" && parent.tagName === "OPTION") parent = parent.parentNode;
    const node = new Element(tag);
    for (const [, key, quoted, single, bare] of part.slice(tag.length + 1).matchAll(/([\w:-]+)(?:="([^"]*)"|='([^']*)'|=([^\s>]+))?/g))
      node.setAttribute(key, decode(quoted ?? single ?? bare ?? ""));
    parent.append(node);
    if (!voidTags.has(node.tagName) && !part.endsWith("/>")) parent = node;
  }
}

// Compound selectors, descendants and comma lists used by the controller.
function selectorFor(selector) {
  const groups = selector.split(",").map(group => group.trim().split(/\s+/).reverse().map(token => {
    const parts = [...token.matchAll(/\[([\w-]+)(?:=["']?([^"'\]]+)["']?)?\]|([.#:]?)([\w-]+)/g)];
    return node => parts.every(([, attr, value, prefix, name]) => {
      if (attr) return value === undefined ? node.hasAttribute(attr) : node.getAttribute(attr) === value;
      if (prefix === "#") return node.id === name;
      if (prefix === ".") return node.classList.contains(name);
      if (prefix === ":") return Boolean(node[name]);
      return node.tagName === name.toUpperCase();
    });
  }));
  return node => groups.some(([match, ...ancestors]) => {
    if (!match(node)) return false;
    let at = node.parentNode;
    for (const ancestor of ancestors) {
      while (at && !ancestor(at)) at = at.parentNode;
      if (!at) return false;
      at = at.parentNode;
    }
    return true;
  });
}

export class Element extends Surface {
  constructor(name, raw = "") {
    super();
    this.tagName = this.nodeName = name.toUpperCase();
    this.nodeType = name === "#text" ? 3 : 1;
    this.nodeValue = raw;
    this.childNodes = [];
    this.attrs = new Map();
    this.dataset = {};
    if (name === "template") this.content = this; // Exercise src/dom-update.js, including preserved panes.
  }
  get firstChild() { return this.childNodes[0]; }
  get firstElementChild() { return this.childNodes.find(node => node.nodeType === 1); }
  get nextSibling() {
    const nodes = this.parentNode.childNodes;
    return nodes[nodes.indexOf(this) + 1];
  }
  get isConnected() { return this === globalThis.document || Boolean(this.parentNode?.isConnected); }
  contains(node) { return node === this || Boolean(node?.parentNode && this.contains(node.parentNode)); }
  insertBefore(node, next) {
    node.remove();
    this.childNodes.splice(next ? this.childNodes.indexOf(next) : this.childNodes.length, 0, node);
    node.parentNode = this;
  }
  append(node) { this.insertBefore(node); }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this), 1);
    this.parentNode = null;
  }
  replaceChildren() {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
  }
  cloneNode(deep) {
    const copy = new Element(this.tagName.toLowerCase(), this.nodeValue);
    for (const [key, value] of this.attrs) copy.setAttribute(key, value);
    if (deep) for (const child of this.childNodes) copy.append(child.cloneNode(true));
    return copy;
  }
  isEqualNode(other) { return this.outerHTML === other.outerHTML; }
  get textContent() { return this.nodeType === 3 ? decode(this.nodeValue) : this.childNodes.map(n => n.textContent).join(""); }
  set textContent(value) { this.innerHTML = String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;"); }
  set innerHTML(html) { this.replaceChildren(); parse(this, html); }
  get innerHTML() { return this.childNodes.map(node => node.outerHTML).join(""); }
  set outerHTML(html) {
    if (!this.parentNode) return;
    const fragment = new Element("template");
    fragment.innerHTML = html;
    while (fragment.firstChild) this.parentNode.insertBefore(fragment.firstChild, this);
    this.remove();
  }
  get outerHTML() {
    if (this.nodeType === 3) return this.nodeValue;
    const tag = this.tagName.toLowerCase();
    const attrs = [...this.attrs].map(([k, v]) => " " + k + '="' + v.replaceAll('"', "&quot;") + '"').join("");
    return "<" + tag + attrs + ">" + (voidTags.has(this.tagName) ? "" : this.innerHTML + "</" + tag + ">");
  }
  get attributes() { return [...this.attrs].map(([name, value]) => ({ name, value })); }
  hasAttribute(name) { return this.attrs.has(name); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }
  setAttribute(name, value) {
    this.attrs.set(name, String(value));
    if (name.startsWith("data-")) this.dataset[dataKey(name)] = String(value);
  }
  removeAttribute(name) {
    this.attrs.delete(name);
    if (name.startsWith("data-")) delete this.dataset[dataKey(name)];
  }
  get classList() {
    const classes = new Set(this.className.split(/\s+/).filter(Boolean));
    const save = () => { this.className = [...classes].join(" "); };
    return {
      contains: key => classes.has(key),
      add(...keys) { keys.forEach(k => classes.add(k)); save(); },
      remove(...keys) { keys.forEach(k => classes.delete(k)); save(); },
      toggle(key, on = !classes.has(key)) { if (on) this.add(key); else this.remove(key); return on; },
    };
  }
  matches(selector) { return selectorFor(selector)(this); }
  closest(selector) {
    const matches = selectorFor(selector);
    for (let at = this; at; at = at.parentNode) if (matches(at)) return at;
    return null;
  }
  querySelectorAll(selector) {
    const matches = selectorFor(selector), found = [];
    function visit(node) {
      for (const child of node.childNodes) if (child.nodeType === 1) {
        if (matches(child)) found.push(child);
        visit(child);
      }
    }
    visit(this);
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  get elements() {
    return Object.fromEntries(this.querySelectorAll("input,textarea,select").filter(n => n.name).map(n => [n.name, n]));
  }
  get value() {
    if (this.liveValue !== undefined) return this.liveValue;
    if (this.tagName === "TEXTAREA") return this.textContent;
    if (this.tagName === "SELECT") return (this.querySelector("[selected]") || this.querySelector("option"))?.value ?? "";
    return this.getAttribute("value") ?? "";
  }
  set value(value) { this.liveValue = String(value); }
  style = { setProperty() {}, removeProperty() {} };
  focus() { if (this.isConnected && !this.disabled) document.activeElement = this; }
  scrollIntoView() {}
  showModal() {
    this.open = true;
    this.modal = true; // lets ":modal" match, as in browsers
    this.previousFocus = document.activeElement;
    (this.querySelector("[autofocus]") || this.querySelector("button,input") || this).focus();
  }
  close() {
    if (!this.open) return;
    this.open = false;
    this.modal = false;
    this.previousFocus?.focus();
    this.dispatchEvent({ type: "close" });
  }
}

for (const name of ["id", "name", "type", "class"]) {
  Object.defineProperty(Element.prototype, name === "class" ? "className" : name, {
    get() { return this.getAttribute(name) ?? ""; },
    set(value) { this.setAttribute(name, value); },
  });
}
for (const name of ["disabled", "checked", "hidden", "open"]) {
  Object.defineProperty(Element.prototype, name, {
    get() { return this.hasAttribute(name); },
    set(value) { if (value) this.setAttribute(name, ""); else this.removeAttribute(name); },
  });
}
